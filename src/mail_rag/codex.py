"""Text generation through the user's authenticated Codex app-server daemon."""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import unix_connect

from .config import settings


class CodexError(RuntimeError):
    """The Codex app-server could not complete a text-only turn."""


class _StdioConnection:
    """Line-delimited JSON connection for the documented Codex CLI transport."""

    def __init__(self, executable: str) -> None:
        resolved = shutil.which(executable)
        if resolved is None and Path(executable).is_file():
            resolved = executable
        if not resolved:
            raise CodexError(f"Codex CLI executable was not found: {executable}")
        try:
            self.process = subprocess.Popen(
                [resolved, "app-server", "--listen", "stdio://"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            raise CodexError(f"Could not start Codex app-server: {exc}") from exc
        self._messages: queue.Queue[str | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read_stdout, name="mail-rag-codex-reader", daemon=True)
        self._reader.start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                if line.strip():
                    self._messages.put(line)
        finally:
            self._messages.put(None)

    def send(self, message: str) -> None:
        """Write one JSON message line to the app-server process.

        Args:
            message: Serialized JSON-RPC message, without a trailing newline.

        Raises:
            OSError: If the app-server process has already stopped.
        """
        if self.process.poll() is not None or self.process.stdin is None:
            raise OSError("Codex app-server process is not running.")
        self.process.stdin.write(message + "\n")
        self.process.stdin.flush()

    def recv(self, timeout: float | None = None) -> str:
        """Read the next message line from the app-server.

        Args:
            timeout: Seconds to wait, or ``None`` to wait indefinitely.

        Returns:
            One non-empty JSON message line without its newline.

        Raises:
            TimeoutError: If no message arrives before the timeout.
            OSError: If the app-server closed its stdout stream.
        """
        try:
            message = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError from exc
        if message is None:
            raise OSError("Codex app-server closed its stdio connection.")
        return message

    def close(self) -> None:
        """Stop the app-server process and close its stdio pipes."""
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        if self.process.stdin:
            self.process.stdin.close()
        if self.process.stdout:
            self.process.stdout.close()


class _AppServer:
    """Minimal JSON-RPC client for one Codex app-server connection."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self._next_id = 1
        self._active_thread_id: str | None = None
        self._active_turn_id: str | None = None
        self._turn_completed = True

    def _send(self, message: dict[str, Any]) -> None:
        """Serialize one JSON-RPC message and write it to the connection."""
        try:
            self.connection.send(json.dumps(message, separators=(",", ":"), ensure_ascii=False))
        except (ConnectionClosed, OSError) as exc:
            raise CodexError("The Codex app-server connection closed while sending a request.") from exc

    def _read(self, deadline: float) -> dict[str, Any]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CodexError("Timed out waiting for the Codex app-server.")
        try:
            message = self.connection.recv(timeout=remaining)
        except TimeoutError as exc:
            raise CodexError("Timed out waiting for the Codex app-server.") from exc
        except (ConnectionClosed, OSError) as exc:
            raise CodexError("The Codex app-server connection closed unexpectedly.") from exc
        try:
            data = json.loads(message)
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CodexError("The Codex app-server returned invalid protocol data.") from exc
        if not isinstance(data, dict):
            raise CodexError("The Codex app-server returned an invalid protocol message.")
        return data

    def _rpc(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            message = self._read(deadline)
            if message.get("id") == request_id:
                if "error" in message:
                    error = message["error"]
                    detail = error.get("message", "request rejected") if isinstance(error, dict) else "request rejected"
                    raise CodexError(f"Codex app-server {method} failed: {detail}")
                result = message.get("result")
                if not isinstance(result, dict):
                    raise CodexError(f"Codex app-server {method} returned an invalid response.")
                return result
            self._handle_unsolicited(message)

    def _handle_unsolicited(self, message: dict[str, Any]) -> None:
        """Reject any app-server request that would require the client to run a tool."""
        if "method" in message and "id" in message:
            self._send({
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32000, "message": "Mail RAG does not provide Codex tool execution."},
            })

    def _interrupt_if_needed(self) -> None:
        if self._active_thread_id and self._active_turn_id and not self._turn_completed:
            try:
                self._rpc(
                    "turn/interrupt",
                    {"threadId": self._active_thread_id, "turnId": self._active_turn_id},
                    timeout=1.0,
                )
            except CodexError:
                pass

    def generate(self, instructions: str, prompt: str, output_schema: dict[str, Any] | None = None) -> str:
        """Run one text-only turn and return the assistant's final response.

        User-configured MCP servers and hosted apps are disabled on the
        thread, and any app-server request for tool execution is rejected.

        Args:
            instructions: System-level guidance for the turn.
            prompt: User content to send to the model.
            output_schema: Optional JSON schema that constrains the reply.

        Returns:
            The assistant's text response.

        Raises:
            CodexError: If the protocol exchange fails or times out.
        """
        timeout = settings.codex_timeout
        self._rpc(
            "initialize",
            {"clientInfo": {"name": "mail-rag", "title": "Mail RAG", "version": "0.1.0"},
             "capabilities": {"experimentalApi": True}},
            timeout=min(timeout, 30.0),
        )
        self._send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

        # Inventory MCP server names locally (without reading the user's
        # config or sending tool descriptions to the model). User-configured
        # servers are disabled on this thread. Codex's hosted apps server is
        # disabled by features.apps below and isn't a config-table entry.
        mcp_status = self._rpc(
            "mcpServerStatus/list",
            {"detail": "toolsAndAuthOnly"},
            timeout=min(timeout, 30.0),
        )
        mcp_servers = {
            server["name"]: {"enabled": False}
            for server in mcp_status.get("data", [])
            if isinstance(server, dict)
            and server.get("pluginId") is None
            and server.get("name") != "codex_apps"
            and isinstance(server.get("name"), str)
        }
        del mcp_status

        thread = self._rpc(
            "thread/start",
            {
                "ephemeral": True,
                "model": settings.codex_model,
                "cwd": settings.codex_runtime_dir,
                "runtimeWorkspaceRoots": [],
                "environments": [],
                "sandbox": "read-only",
                "approvalPolicy": "untrusted",
                "developerInstructions": instructions,
                "config": {
                    "features.plugins": False,
                    "features.apps": False,
                    "features.shell_tool": False,
                    "features.unified_exec": False,
                    "features.code_mode": False,
                    "features.code_mode_host": False,
                    "features.browser_use": False,
                    "features.browser_use_external": False,
                    "features.computer_use": False,
                    "mcp_servers": mcp_servers,
                },
            },
            timeout=min(timeout, 60.0),
        )
        thread_obj = thread.get("thread")
        thread_id = thread_obj.get("id") if isinstance(thread_obj, dict) else None
        if not isinstance(thread_id, str) or not thread_id:
            raise CodexError("Codex app-server did not return an ephemeral thread ID.")
        self._active_thread_id = thread_id

        thread_mcp_status = self._rpc(
            "mcpServerStatus/list",
            {"threadId": thread_id, "detail": "toolsAndAuthOnly"},
            timeout=min(timeout, 30.0),
        )
        if any(isinstance(server, dict) and bool(server.get("tools")) for server in thread_mcp_status.get("data", [])):
            raise CodexError("Codex app-server exposes MCP tools to this Mail RAG thread; refusing to send mail context.")

        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
            "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
            "approvalPolicy": "untrusted",
            "runtimeWorkspaceRoots": [],
            "environments": [],
        }
        if output_schema is not None:
            params["outputSchema"] = output_schema
        self._send({"jsonrpc": "2.0", "id": self._next_id, "method": "turn/start", "params": params})
        turn_start_id = self._next_id
        self._next_id += 1
        self._turn_completed = False

        deadline = time.monotonic() + timeout
        turn_id: str | None = None
        interrupt_sent = False
        text_parts: list[str] = []
        total_chars = 0
        while True:
            message = self._read(deadline)
            if message.get("id") == turn_start_id:
                if "error" in message:
                    error = message["error"]
                    detail = error.get("message", "request rejected") if isinstance(error, dict) else "request rejected"
                    raise CodexError(f"Codex app-server turn/start failed: {detail}")
                response = message.get("result")
                if isinstance(response, dict):
                    turn_obj = response.get("turn")
                    if isinstance(turn_obj, dict) and isinstance(turn_obj.get("id"), str):
                        turn_id = turn_obj["id"]
                        self._active_turn_id = turn_id
                continue

            self._handle_unsolicited(message)
            method = message.get("method")
            notification = message.get("params", {})
            if not isinstance(notification, dict):
                continue
            if method == "turn/started":
                turn_obj = notification.get("turn")
                if isinstance(turn_obj, dict) and isinstance(turn_obj.get("id"), str):
                    turn_id = turn_obj["id"]
                    self._active_turn_id = turn_id
            elif method == "item/agentMessage/delta":
                delta = notification.get("delta")
                if isinstance(delta, str):
                    total_chars += len(delta)
                    if total_chars > 200_000:
                        raise CodexError("Codex returned an unexpectedly large answer.")
                    text_parts.append(delta)
            elif method == "item/started":
                item = notification.get("item")
                item_type = str(item.get("type", "")).lower() if isinstance(item, dict) else ""
                if any(marker in item_type for marker in ("tool", "command", "change", "execution", "browser", "computer")) and turn_id and not interrupt_sent:
                    self._send({
                        "jsonrpc": "2.0", "id": self._next_id, "method": "turn/interrupt",
                        "params": {"threadId": thread_id, "turnId": turn_id},
                    })
                    self._next_id += 1
                    interrupt_sent = True
            elif method == "turn/completed":
                turn_obj = notification.get("turn")
                if not isinstance(turn_obj, dict):
                    raise CodexError("Codex app-server returned an invalid turn completion.")
                self._turn_completed = True
                status = turn_obj.get("status")
                if status != "completed":
                    error = turn_obj.get("error")
                    message_text = error.get("message") if isinstance(error, dict) else None
                    detail = message_text or f"turn status was {status!r}"
                    raise CodexError(f"Codex app-server did not complete the turn: {detail}")
                output = "".join(text_parts).strip()
                if not output:
                    output = _assistant_text(turn_obj)
                if not output:
                    raise CodexError("Codex app-server completed without an assistant message.")
                return output


def _assistant_text(turn: dict[str, Any]) -> str:
    items = turn.get("items")
    if not isinstance(items, list):
        return ""
    parts: list[str] = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") not in {"agentMessage", "assistantMessage"}:
            continue
        text = item.get("text")
        if isinstance(text, str):
            parts.append(text)
            continue
        content = item.get("content")
        if isinstance(content, list):
            parts.extend(entry["text"] for entry in content if isinstance(entry, dict) and isinstance(entry.get("text"), str))
    return "\n".join(parts).strip()


def generate_text(instructions: str, prompt: str, output_schema: dict[str, Any] | None = None) -> str:
    """Generate text through the signed-in local Codex app-server.

    Args:
        instructions: System-level guidance for the text generation turn.
        prompt: User content to send to the app-server.
        output_schema: Optional JSON schema for a structured response.

    Returns:
        The assistant's text response.

    Raises:
        CodexError: If the CLI, app-server, or requested turn fails.
    """
    # Prefer the current user's socket where an app-server daemon is available.
    # On macOS the desktop app may not expose this private socket; the supported
    # CLI stdio transport then provides the same signed-in Codex account.
    socket_path = Path(settings.codex_socket)
    if not socket_path.is_socket():
        user_socket = Path.home() / ".codex/app-server-control/app-server-control.sock"
        if user_socket.is_socket():
            socket_path = user_socket
    socket_error: Exception | None = None
    if socket_path.is_socket():
        try:
            with unix_connect(
                path=socket_path,
                open_timeout=min(settings.codex_timeout, 15.0),
                close_timeout=2.0,
                max_size=16_000_000,
            ) as connection:
                app_server = _AppServer(connection)
                try:
                    return app_server.generate(instructions, prompt, output_schema)
                finally:
                    app_server._interrupt_if_needed()
        except (CodexError, ConnectionClosed, OSError, TimeoutError) as exc:
            socket_error = exc

    connection = _StdioConnection(settings.codex_bin)
    try:
        app_server = _AppServer(connection)
        try:
            return app_server.generate(instructions, prompt, output_schema)
        finally:
            app_server._interrupt_if_needed()
    except CodexError:
        raise
    except (OSError, TimeoutError) as exc:
        detail = f"; socket attempt also failed: {socket_error}" if socket_error else ""
        raise CodexError(f"Codex app-server stdio request failed: {exc}{detail}") from exc
    finally:
        connection.close()

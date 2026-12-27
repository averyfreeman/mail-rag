import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import starlightThemeDracula from "starlight-theme-dracula";

export default defineConfig({
  site: "https://averyfreeman.github.io",
  base: "/mail-rag/",
  integrations: [
    starlight({
      title: "Mail RAG",
      description:
        "Local Gmail archive, search, and review-first cleanup assistant.",
      plugins: [starlightThemeDracula()],
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/averyfreeman/mail-rag",
        },
      ],
      editLink: {
        baseUrl: "https://github.com/averyfreeman/mail-rag/edit/main/docs/",
      },
      sidebar: [
        { label: "Get started", slug: "setup" },
        {
          label: "Guides",
          items: [
            "search-and-triage",
            "sync",
            "gmail-sync-recovery",
            "embeddings",
          ],
        },
        { label: "Architecture", slug: "architecture" },
        { label: "Terminal demo", slug: "demos" },
        {
          label: "Python API",
          items: [{ autogenerate: { directory: "reference" } }],
        },
        { label: "Documentation development", slug: "contributing" },
      ],
    }),
  ],
});

const selectPage = document.getElementById("select-page");

if (selectPage) {
  selectPage.addEventListener("change", () => {
    document.querySelectorAll('input[name="senders"]').forEach((checkbox) => {
      checkbox.checked = selectPage.checked && checkbox.dataset.protected !== "true";
    });
  });
}

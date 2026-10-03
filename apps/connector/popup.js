document.querySelector("#open-aavso").addEventListener("click", () => {
  chrome.tabs.create({ url: "https://apps.aavso.org/exosite/submit", active: true });
});

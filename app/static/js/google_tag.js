(function () {
  var currentScript = document.currentScript;
  if (!currentScript) {
    return;
  }
  var measurementId = (currentScript.dataset.googleTagId || "").trim();
  if (!measurementId) {
    return;
  }

  window.dataLayer = window.dataLayer || [];
  function gtag() {
    window.dataLayer.push(arguments);
  }
  window.gtag = window.gtag || gtag;
  window.gtag("js", new Date());
  window.gtag("config", measurementId);
})();

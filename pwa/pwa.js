if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/stockauto/sw.js", { scope: "/stockauto/" }).catch(function () {});
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/stockauto/sw.js", { scope: "/stockauto/" }).catch(function () {});
}

// 앱 설치 안내: 크롬(안드로이드 등)이 설치 가능하다고 알려 주면(beforeinstallprompt) 화면 아래에 "앱 설치" 버튼을 보여 줍니다.
// 이미 앱으로 실행 중이면 보이지 않고, "나중에"를 누르면 7일간 숨깁니다. 아이폰 사파리는 설치 이벤트가 없어 안내 문구만 보여 줍니다.
(function () {
  var KEY = "stockauto_install_hidden_until";
  var standalone = (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone === true;
  if (standalone) return;
  try {
    if (Number(localStorage.getItem(KEY) || 0) > Date.now()) return;
  } catch (e) { /* 저장소를 못 써도 안내는 보여 줍니다 */ }

  var bar = null;
  function hideFor(days) {
    try { localStorage.setItem(KEY, String(Date.now() + days * 86400000)); } catch (e) { /* 무시 */ }
    remove();
  }
  function remove() {
    if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
    bar = null;
  }
  function show(message, buttonLabel, onInstall) {
    if (bar) return;
    bar = document.createElement("div");
    bar.setAttribute("role", "region");
    bar.setAttribute("aria-label", "앱 설치 안내");
    var s = bar.style;
    s.position = "fixed"; s.left = "12px"; s.right = "12px"; s.bottom = "12px"; s.zIndex = "50";
    s.display = "flex"; s.alignItems = "center"; s.gap = "10px"; s.flexWrap = "wrap";
    s.padding = "12px 14px"; s.borderRadius = "12px";
    s.background = "var(--surface, #14231d)"; s.color = "var(--text, #e8f1ec)";
    s.border = "1px solid var(--accent, #2fa57f)"; s.boxShadow = "0 6px 24px rgba(0,0,0,.35)";
    s.fontSize = "14px";
    var text = document.createElement("span");
    text.textContent = message;
    text.style.flex = "1 1 160px";
    bar.appendChild(text);
    function button(label, primary, handler) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.style.minHeight = "40px"; b.style.padding = "0 14px"; b.style.borderRadius = "8px"; b.style.cursor = "pointer";
      b.style.font = "inherit"; b.style.fontWeight = "700";
      b.style.border = "1px solid var(--accent, #2fa57f)";
      b.style.background = primary ? "var(--accent, #2fa57f)" : "transparent";
      b.style.color = primary ? "var(--on-accent, #04120c)" : "var(--accent, #2fa57f)";
      b.addEventListener("click", handler);
      bar.appendChild(b);
    }
    if (buttonLabel) button(buttonLabel, true, onInstall);
    button(buttonLabel ? "나중에" : "닫기", false, function () { hideFor(7); });
    document.body.appendChild(bar);
  }

  var deferred = null;
  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();   // 크롬의 기본 미니 안내 대신 이 버튼으로 설치를 시작합니다
    deferred = event;
    var start = function () {
      show("stockAuto를 앱으로 설치하면 홈 화면에서 바로 열 수 있어요.", "앱 설치", function () {
        if (!deferred) return;
        var prompt = deferred;
        deferred = null;
        prompt.prompt();
        prompt.userChoice.then(function (choice) {
          if (choice && choice.outcome === "accepted") remove(); else hideFor(7);
        }).catch(remove);
      });
    };
    if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
  });
  window.addEventListener("appinstalled", remove);

  // 아이폰 사파리: 설치 이벤트가 없어서 방법만 안내합니다.
  var ua = window.navigator.userAgent || "";
  var iosSafari = /iPhone|iPad|iPod/.test(ua) && /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS/.test(ua);
  if (iosSafari) {
    var tip = function () { show("앱으로 쓰려면 아래 공유 버튼 → 홈 화면에 추가를 누르세요.", null, null); };
    if (document.body) tip(); else document.addEventListener("DOMContentLoaded", tip);
  }
})();

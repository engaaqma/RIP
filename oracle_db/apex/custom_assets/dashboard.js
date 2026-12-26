/* ============================================================================
 * Stage 7: RIP_APEX UI Helper Script (AUT-13, APX-09, APX-11)
 * SECURITY: Contains ZERO tokens, secrets, or direct FastAPI calls.
 * All API communication happens server-side via RIP_APEX.pkg_api_bridge.
 * ============================================================================ */

(function (window, document) {
  "use strict";

  var THEME_KEY = "rip_apex_theme";

  function applyTheme(theme) {
    var resolved = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", resolved);
    if (document.body) {
      document.body.classList.toggle("t-PageBody--dark", resolved === "dark");
    }
    try {
      window.localStorage.setItem(THEME_KEY, resolved);
    } catch (_err) {
      // Ignore storage errors in restricted browser modes
    }
  }

  function toggleTheme() {
    var current = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(current === "dark" ? "light" : "dark");
  }

  function formatLocalCurrency(amount, currencyCode) {
    var code = (currencyCode || "YER").toUpperCase();
    var num = Number(amount);
    if (!Number.isFinite(num)) {
      return "-";
    }
    // UX-07: YER formatted without fractional decimals
    var decimals = code === "YER" ? 0 : 2;
    return num.toLocaleString("ar-YE", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }) + " " + code;
  }

  function init() {
    document.documentElement.setAttribute("dir", "rtl");
    document.documentElement.setAttribute("lang", "ar");
    var saved = "light";
    try {
      saved = window.localStorage.getItem(THEME_KEY) || "light";
    } catch (_err) {
      saved = "light";
    }
    applyTheme(saved);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.RIPApexUI = {
    applyTheme: applyTheme,
    toggleTheme: toggleTheme,
    formatLocalCurrency: formatLocalCurrency,
  };
})(window, document);

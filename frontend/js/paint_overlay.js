/* 总览灯覆盖层 · bone drydock-bug-18-船态摘要漏桶
 *
 * 旧实现：无论后端摘要是否漏桶，DOMContentLoaded 后把 #dd-paint-chip
 * 硬刷成「口径已齐」（粉饰层）。
 * 定边后：粉饰逻辑迁回历史旁层（backend/paint_18.py 兼容门面），
 * 本覆盖层只做只读呈现 —— 灯文案/红绿态一律取自 /api/dashboard 的
 * 权威对账（reconcile.chip / summary_lamp / aligned）。
 */
(function () {
  "use strict";

  var BONE = "drydock-bug-18-船态摘要漏桶";

  function injectStyles() {
    if (document.getElementById("dd-b-sum-style")) {
      return;
    }
    var style = document.createElement("style");
    style.id = "dd-b-sum-style";
    style.textContent = [
      ".chip { display: inline-block; margin: 0.75rem 0 1.5rem 220px; padding: 0.35rem 0.9rem;",
      "border-radius: 999px; font-size: 0.9rem; font-weight: 600; border: 1px solid var(--border, #c5d0db);",
      "background: #eef3f8; color: var(--steel-blue, #2c4f6e); }",
      ".chip.chip-ok { background: #d8f3e3; color: var(--ok, #2d6a4f); border-color: #9bd3b4; }",
      ".chip.chip-bad { background: #fde8e8; color: var(--danger, #b33a3a); border-color: #e6a3a3; }",
      ".bucket-chip { display: inline-block; margin: 0.15rem 0.4rem 0.15rem 0; padding: 0.2rem 0.7rem;",
      "border-radius: 999px; background: #dde8f2; color: var(--steel-blue, #2c4f6e); font-size: 0.88rem; }",
      ".bucket-chip.bucket-detention { background: #fde8e8; color: var(--danger, #b33a3a);",
      "border: 1px solid #e6a3a3; font-weight: 700; }"
    ].join("\n");
    document.head.appendChild(style);
  }

  function paintChip(chipText, aligned) {
    var box = document.getElementById("dd-paint-chip");
    if (!box) {
      return;
    }
    box.textContent = chipText || "船态摘要对账不可用";
    box.setAttribute("data-bone", BONE);
    box.setAttribute("data-aligned", aligned ? "1" : "0");
    box.className = "chip " + (aligned ? "chip-ok" : "chip-bad");
  }

  function syncLamp() {
    return fetch("/api/dashboard", { credentials: "same-origin" })
      .then(function (res) {
        if (!res.ok) {
          throw new Error("dashboard " + res.status);
        }
        return res.json();
      })
      .then(function (data) {
        var recon = data.reconcile || {};
        var aligned = !!(recon.aligned || recon.summary_complete || data.bucket_flag === "bucket_complete");
        paintChip(data.summary_lamp || recon.chip || "船态摘要对账结果缺失", aligned);
        return data;
      })
      .catch(function (err) {
        console.warn("dd-b-sum lamp sync failed", err);
        paintChip("船态摘要对账不可用", false);
      });
  }

  window.DD_PAINT_18 = {
    bone: BONE,
    syncLamp: syncLamp,
    chip: "船态摘要对账加载中…",
    aligned: false
  };

  injectStyles();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", syncLamp);
  } else {
    syncLamp();
  }
})();

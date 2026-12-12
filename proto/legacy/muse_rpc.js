// Minimal DOM-side driver for the Muse chat page. One call = one operation.
// No screenshots, no accessibility snapshots: text in, text out.
//
// Usage from the browser tool: evaluate(EXPR) where EXPR is one of the
// functions below, serialized. Every function returns a JSON string.
//
//   __fleetReady()          -> {"ready":bool,"composer":bool,"busy":bool}
//   __fleetSend("text")     -> {"sent":bool,"len":int}
//   __fleetLast()           -> {"text":str}
//   __fleetWaitIdle(8000)   -> {"idle":bool,"text":str}
//
// The composer is React-controlled: setting .value directly is ignored, so the
// native setter + input event is required. Enter sends; Shift+Enter newlines.
(function () {
  if (window.__fleet) return "already-installed";

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const composer = () =>
    document.querySelector('textarea') ||
    document.querySelector('div[contenteditable="true"]') ||
    document.querySelector('[role="textbox"]');

  const isBusy = () => {
    const labels = Array.from(document.querySelectorAll('button,[role="button"],[aria-label]'))
      .map((e) => (e.innerText || e.getAttribute('aria-label') || '').trim().toLowerCase());
    return labels.some((t) => /stop|停止|取消|cancel/.test(t));
  };

  const bubbles = () =>
    Array.from(document.querySelectorAll('[data-message-role], article, [class*="message"]'))
      .filter((e) => (e.innerText || '').trim().length > 0);

  window.__fleet = {
    async ready() {
      return JSON.stringify({
        ready: document.readyState === 'complete',
        composer: !!composer(),
        busy: isBusy(),
        url: location.href,
      });
    },

    async send(text) {
      const box = composer();
      if (!box) return JSON.stringify({ sent: false, error: 'no composer' });
      box.focus();
      if (box.tagName === 'TEXTAREA' || box.tagName === 'INPUT') {
        const setter = Object.getOwnPropertyDescriptor(
          box.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype,
          'value'
        ).set;
        setter.call(box, text);
      } else {
        box.textContent = text;
      }
      box.dispatchEvent(new Event('input', { bubbles: true }));
      await sleep(120);
      box.dispatchEvent(new KeyboardEvent('keydown', {
        key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true,
      }));
      await sleep(150);
      const left = (box.value || box.textContent || '').length;
      return JSON.stringify({ sent: left === 0, len: text.length, leftover: left });
    },

    async last() {
      const all = bubbles();
      const text = all.length ? (all[all.length - 1].innerText || '') : '';
      return JSON.stringify({ text: text.slice(-8000) });
    },

    async waitIdle(ms) {
      const deadline = Date.now() + (ms || 8000);
      let lastLen = -1;
      let stable = 0;
      while (Date.now() < deadline) {
        await sleep(500);
        const all = bubbles();
        const text = all.length ? (all[all.length - 1].innerText || '') : '';
        if (!isBusy()) {
          if (text.length === lastLen) stable += 1; else { stable = 0; lastLen = text.length; }
          if (stable >= 3) return JSON.stringify({ idle: true, text: text.slice(-8000) });
        }
      }
      const all = bubbles();
      return JSON.stringify({
        idle: false,
        text: all.length ? (all[all.length - 1].innerText || '').slice(-8000) : '',
      });
    },
  };

  return "installed";
})();

// Optional browser smoke helper for Phase QA.
//
// Paste this in DevTools before manual no-write smoke testing, or load it from a
// browser automation harness. It fails fast if the page tries to call protected
// Meta write endpoints during no-write QA.
(function installNoWriteInterception() {
  const blocked = new Set([
    'POST /api/upload/file',
    'POST /api/upload/batch',
    'POST /api/meta/adset/create',
    'POST /api/meta/campaign/create',
  ]);

  function normalize(input, method) {
    const url = typeof input === 'string' ? input : input && input.url;
    const path = new URL(url, window.location.origin).pathname;
    return `${String(method || 'GET').toUpperCase()} ${path}`;
  }

  const originalFetch = window.fetch.bind(window);
  window.fetch = function guardedFetch(input, init) {
    const method = (init && init.method) || (input && input.method) || 'GET';
    const key = normalize(input, method);
    if (blocked.has(key)) {
      throw new Error(`No-write QA blocked ${key}`);
    }
    return originalFetch(input, init);
  };

  const originalOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function guardedOpen(method, url) {
    const key = normalize(url, method);
    if (blocked.has(key)) {
      throw new Error(`No-write QA blocked ${key}`);
    }
    return originalOpen.apply(this, arguments);
  };

  window.__ATLAS_NO_WRITE_QA__ = true;
})();

/*
 * Test stand-in for Omnisend's https://omnisnippet1.com/inshop/launcher-v2.js (setup docker/mocks/omnisend).
 * It is NOT Omnisend code and renders nothing (no forms, no pop-up): it takes over window.omnisend like the real
 * launcher, and reports every command the shop pushed (accountID, track $pageViewed, viewed product, started
 * checkout ...) to the mock as POST /inshop/autotest/track, so a test can assert them in the request journal.
 */
(function () {
  'use strict';
  var endpoint = 'https://omnisnippet1.com/inshop/autotest/track';
  var queued = Array.isArray(window.omnisend) ? window.omnisend.slice() : [];
  var accountID = null;

  function report(command) {
    if (!command || !command.length) {
      return;
    }
    if (command[0] === 'accountID') {
      accountID = command[1];
    }
    var body = JSON.stringify({
      accountID: accountID,
      command: String(command[0]),
      event: command.length > 1 ? command[1] : null,
      properties: command.length > 2 ? command[2] : null,
      page: window.location.href
    });
    try {
      // no-cors + text/plain: a simple request, no preflight; the answer is not read
      window.fetch(endpoint, { method: 'POST', mode: 'no-cors', keepalive: true, body: body });
    } catch (e) {
      // a reporting failure must never break the page, as with the real launcher
    }
  }

  window.omnisend = {
    autotest: true,
    push: function () {
      for (var i = 0; i < arguments.length; i++) {
        report(arguments[i]);
      }
      return 0;
    }
  };
  for (var i = 0; i < queued.length; i++) {
    report(queued[i]);
  }
})();

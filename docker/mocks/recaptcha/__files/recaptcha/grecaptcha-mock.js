/*
 * Google reCAPTCHA api.js - autotest mock (setup docker/mocks/recaptcha). Not Google's code: it loads nothing else
 * (no www.gstatic.com), shows no badge and scores nobody. It answers the calls a shop makes:
 *
 *   v3 (api.js?render=<site key>): grecaptcha.ready(cb), grecaptcha.execute(siteKey, {action}) -> Promise<token>.
 *   v2 (api.js without render, e.g. blogmodule comments): every .g-recaptcha element gets a filled
 *      g-recaptcha-response textarea; grecaptcha.render / getResponse / reset.
 *
 * Token = "autotest-<action>", or "autotest-<variant>.<action>" when the page asks for a variant - the siteverify
 * stubs read both parts back (default: success, score 0.9, the same action). A test picks a variant per page,
 * independent of the shared scenario, with page.addInitScript(() => { window.autotestRecaptcha = 'low-score'; })
 * or a cookie autotest_recaptcha=low-score on the shop's domain:
 *   low-score | invalid-token | action-mismatch | gateway-error | gateway-timeout | malformed  -> siteverify variant
 *   execute-error   -> execute() rejects (reCAPTCHA failing in the browser: no token at all)
 *   execute-hangs   -> execute() never settles
 * execute() with a site key other than the one in ?render= rejects, as Google's does.
 */
(function () {
    'use strict';

    var script = document.currentScript;
    var src = script && script.src ? script.src : '';
    var renderMatch = /[?&]render=([^&#]*)/.exec(src);
    var renderKey = renderMatch ? decodeURIComponent(renderMatch[1].replace(/\+/g, ' ')) : '';
    var readyQueue = [];
    var isReady = false;

    function variant() {
        if (typeof window.autotestRecaptcha === 'string' && window.autotestRecaptcha !== '') {
            return window.autotestRecaptcha;
        }
        var cookie = /(?:^|;\s*)autotest_recaptcha=([^;]*)/.exec(document.cookie || '');

        return cookie ? decodeURIComponent(cookie[1]) : '';
    }

    function tokenFor(action) {
        var chosen = variant();

        return 'autotest-' + (chosen ? chosen + '.' : '') + action;
    }

    function ready(callback) {
        if (typeof callback !== 'function') {
            return;
        }
        if (isReady) {
            setTimeout(callback, 0);
        } else {
            readyQueue.push(callback);
        }
    }

    function execute(siteKey, options) {
        var action = options && typeof options.action === 'string' && options.action !== '' ? options.action : 'homepage';

        return new Promise(function (resolve, reject) {
            if (renderKey === '' || siteKey !== renderKey) {
                reject(new Error('Invalid site key or not loaded in api.js: ' + siteKey));
                return;
            }
            if (!/^[A-Za-z0-9_\/]+$/.test(action)) {
                reject(new Error('Invalid action name: ' + action));
                return;
            }
            var chosen = variant();
            if (chosen === 'execute-error') {
                reject(new Error('autotest: reCAPTCHA execute failed'));
                return;
            }
            if (chosen === 'execute-hangs') {
                return;
            }
            setTimeout(function () {
                resolve(tokenFor(action));
            }, 10);
        });
    }

    var widgets = [];

    function render(container) {
        var element = typeof container === 'string' ? document.getElementById(container) : container;
        if (!element) {
            throw new Error('reCAPTCHA placeholder element must be an element or id');
        }
        var response = element.querySelector('textarea[name="g-recaptcha-response"]');
        if (!response) {
            response = document.createElement('textarea');
            response.name = 'g-recaptcha-response';
            response.className = 'g-recaptcha-response';
            response.style.display = 'none';
            element.appendChild(response);
        }
        response.value = tokenFor('v2');
        element.setAttribute('data-autotest-recaptcha', 'rendered');
        widgets.push(response);

        return widgets.length - 1;
    }

    function widget(id) {
        return widgets[typeof id === 'number' ? id : 0];
    }

    window.grecaptcha = {
        ready: ready,
        execute: execute,
        render: render,
        getResponse: function (id) {
            var response = widget(id);

            return response ? response.value : '';
        },
        reset: function (id) {
            var response = widget(id);
            if (response) {
                response.value = tokenFor('v2');
            }
        }
    };

    function finish() {
        if (renderKey === '') {
            var placeholders = document.querySelectorAll('.g-recaptcha');
            for (var i = 0; i < placeholders.length; i++) {
                if (!placeholders[i].getAttribute('data-autotest-recaptcha')) {
                    render(placeholders[i]);
                }
            }
        }
        isReady = true;
        var queued = readyQueue;
        readyQueue = [];
        for (var j = 0; j < queued.length; j++) {
            setTimeout(queued[j], 0);
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', finish);
    } else {
        setTimeout(finish, 0);
    }
})();

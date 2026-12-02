/*
 * Cookiebot consent banner (uc.js) - autotest shim served by the outside-service mock (setup docker/mocks/cookiebot).
 * Not Cookiebot's code: what a shop relies on, with Cookiebot's own names so a test written against it reads the same
 * on the real banner:
 *   - the <script id="Cookiebot" data-cbid data-culture> tag; uc.js loads https://consent.cookiebot.com/<cbid>/cc.js,
 *     which only the test Domain Group ID answers (a wrong one is an unmatched request and no banner);
 *   - the dialog #CybotCookiebotDialog with #CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll (allow all),
 *     #CybotCookiebotDialogBodyButtonDecline (necessary only), #CybotCookiebotDialogBodyLevelButtonLevelOptinAllowallSelection
 *     (allow selection) and the checkboxes #CybotCookiebotDialogBodyLevelButton{Preferences,Statistics,Marketing};
 *   - the CookieConsent cookie in Cookiebot's format ({stamp:'..',necessary:true,preferences:..,statistics:..,
 *     marketing:..,method:'explicit',ver:1,utc:..,region:'..'}), one year, path /; with it the banner stays hidden
 *     and the consent is restored, so a test may set the cookie instead of clicking;
 *   - window.Cookiebot / window.CookieConsent: consent.{necessary,preferences,statistics,marketing}, consented, declined,
 *     hasResponse, show(), hide(), renew(), submitCustomConsent(), withdraw(), runScripts();
 *   - the events CookiebotOnDialogInit, CookiebotOnDialogDisplay, CookiebotOnConsentReady, CookiebotOnLoad,
 *     CookiebotOnAccept, CookiebotOnDecline, CookiebotOnTagsExecuted and the CookiebotCallback_On* functions;
 *   - manual blocking: <script type="text/plain" data-cookieconsent="..."> runs and [data-cookieblock-src] gets its
 *     src once every listed category is granted; .cookieconsent-optin-<category> / -optout-<category> shown or hidden;
 *   - Google Consent Mode: gtag('consent', 'update', ...) when the page has gtag, and the dataLayer events
 *     cookie_consent_update / cookie_consent_preferences / _statistics / _marketing.
 */
(function () {
  'use strict';

  if (window.Cookiebot && window.Cookiebot.autotest) {
    return;
  }

  var COOKIE = 'CookieConsent';
  var CATEGORIES = ['preferences', 'statistics', 'marketing'];
  var tag = document.getElementById('Cookiebot') || document.currentScript;
  var cbid = tag ? (tag.getAttribute('data-cbid') || '') : '';
  var culture = String((tag && tag.getAttribute('data-culture')) || document.documentElement.lang || 'en').toLowerCase().substring(0, 2);
  var TEXTS = {
    en: ['This website uses cookies', 'We use cookies to personalise content and ads, to provide social media features and to analyse our traffic.', 'Necessary', 'Preferences', 'Statistics', 'Marketing', 'Deny', 'Allow selection', 'Allow all'],
    lt: ['Ši svetainė naudoja slapukus', 'Slapukus naudojame turiniui ir reklamai pritaikyti, socialinių tinklų funkcijoms teikti ir srautui analizuoti.', 'Būtini', 'Nuostatos', 'Statistika', 'Rinkodara', 'Atmesti', 'Leisti pasirinktus', 'Leisti visus'],
    lv: ['Šī vietne izmanto sīkdatnes', 'Mēs izmantojam sīkdatnes, lai personalizētu saturu un reklāmas, nodrošinātu sociālo mediju funkcijas un analizētu datplūsmu.', 'Nepieciešamās', 'Preferences', 'Statistika', 'Mārketings', 'Noraidīt', 'Atļaut izvēlētās', 'Atļaut visas'],
    et: ['See veebisait kasutab küpsiseid', 'Kasutame küpsiseid sisu ja reklaamide isikupärastamiseks, sotsiaalmeedia funktsioonide pakkumiseks ja liikluse analüüsimiseks.', 'Vajalik', 'Eelistused', 'Statistika', 'Turundus', 'Keela', 'Luba valik', 'Luba kõik'],
    ru: ['Этот сайт использует файлы cookie', 'Мы используем файлы cookie для персонализации контента и рекламы, функций социальных сетей и анализа трафика.', 'Необходимые', 'Предпочтения', 'Статистика', 'Маркетинг', 'Отклонить', 'Разрешить выбранные', 'Разрешить все']
  };
  var text = TEXTS[culture] || TEXTS.en;
  var dialog = null;
  var configured = false;

  function emptyConsent() {
    return {necessary: true, preferences: false, statistics: false, marketing: false, stamp: '0', method: null};
  }

  var Cookiebot = {
    autotest: true,
    cbid: cbid,
    culture: culture,
    consent: emptyConsent(),
    consented: false,
    declined: false,
    hasResponse: false,
    doNotTrack: false,
    consentID: '0',
    consentUTC: null,
    regulations: {gdprApplies: true, ccpaApplies: false, lgpdApplies: false},
    version: 'autotest',
    show: function () {
      showDialog();
    },
    hide: function () {
      hideDialog();
    },
    renew: function () {
      showDialog();
    },
    submitCustomConsent: function (preferences, statistics, marketing) {
      submit({preferences: !!preferences, statistics: !!statistics, marketing: !!marketing});
    },
    withdraw: function () {
      submit({preferences: false, statistics: false, marketing: false});
    },
    runScripts: function () {
      runScripts();
    },
    getScript: function (url, async, callback) {
      var script = document.createElement('script');
      script.src = url;
      script.async = async !== false;
      if (callback) {
        script.onload = callback;
      }
      document.head.appendChild(script);
    },
    // cc.js (the Domain Group's configuration) calls this; nothing happens before it, as with the real banner
    autotestConfigure: function () {
      if (!configured) {
        configured = true;
        start();
      }
    }
  };
  window.Cookiebot = Cookiebot;
  window.CookieConsent = Cookiebot;

  function emit(name) {
    var event;
    try {
      event = new Event(name);
    } catch (e) {
      event = document.createEvent('Event');
      event.initEvent(name, false, false);
    }
    window.dispatchEvent(event);
    var callback = window['CookiebotCallback_' + name.replace(/^Cookiebot/, '')];
    if (typeof callback === 'function') {
      try {
        callback();
      } catch (e) {
        if (window.console) {
          window.console.error(e);
        }
      }
    }
  }

  function readCookie() {
    var match = document.cookie.match(/(?:^|;\s*)CookieConsent=([^;]*)/);
    if (!match) {
      return null;
    }
    var value;
    try {
      value = decodeURIComponent(match[1]);
    } catch (e) {
      value = match[1];
    }
    if (value === '-1') {
      return {necessary: true, preferences: true, statistics: true, marketing: true, stamp: '-1', method: 'implied', utc: null};
    }
    var consent = {necessary: true};
    var complete = true;
    CATEGORIES.forEach(function (category) {
      var found = value.match(new RegExp('[{,]' + category + ':(true|false)'));
      complete = complete && !!found;
      consent[category] = !!found && found[1] === 'true';
    });
    if (!complete) {
      return null;
    }
    var stamp = value.match(/stamp:'([^']*)'/);
    var method = value.match(/method:'([^']*)'/);
    var utc = value.match(/utc:(\d+)/);
    consent.stamp = stamp ? stamp[1] : '0';
    consent.method = method ? method[1] : 'explicit';
    consent.utc = utc ? parseInt(utc[1], 10) : null;
    return consent;
  }

  function writeCookie(consent) {
    var value = '{stamp:%27' + encodeURIComponent(consent.stamp) + '%27'
      + '%2Cnecessary:true'
      + '%2Cpreferences:' + consent.preferences
      + '%2Cstatistics:' + consent.statistics
      + '%2Cmarketing:' + consent.marketing
      + '%2Cmethod:%27' + consent.method + '%27'
      + '%2Cver:1'
      + '%2Cutc:' + consent.utc
      + '%2Cregion:%27' + culture + '%27}';
    var expires = new Date(consent.utc + 365 * 24 * 3600 * 1000).toUTCString();
    document.cookie = COOKIE + '=' + value + ';path=/;expires=' + expires + ';SameSite=Lax'
      + (location.protocol === 'https:' ? ';Secure' : '');
  }

  function newStamp() {
    var alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    var stamp = 'autotest';
    for (var i = 0; i < 40; i++) {
      stamp += alphabet.charAt(Math.floor(Math.random() * alphabet.length));
    }
    return stamp + '==';
  }

  function apply(consent) {
    Cookiebot.consent = {
      necessary: true,
      preferences: !!consent.preferences,
      statistics: !!consent.statistics,
      marketing: !!consent.marketing,
      stamp: consent.stamp,
      method: consent.method
    };
    Cookiebot.consentID = consent.stamp;
    Cookiebot.consentUTC = consent.utc ? new Date(consent.utc) : null;
    Cookiebot.hasResponse = true;
    Cookiebot.consented = Cookiebot.consent.preferences || Cookiebot.consent.statistics || Cookiebot.consent.marketing;
    Cookiebot.declined = !Cookiebot.consented;
  }

  function consentMode() {
    var granted = function (value) {
      return value ? 'granted' : 'denied';
    };
    if (typeof window.gtag === 'function') {
      window.gtag('consent', 'update', {
        ad_personalization: granted(Cookiebot.consent.marketing),
        ad_storage: granted(Cookiebot.consent.marketing),
        ad_user_data: granted(Cookiebot.consent.marketing),
        analytics_storage: granted(Cookiebot.consent.statistics),
        functionality_storage: granted(Cookiebot.consent.preferences),
        personalization_storage: granted(Cookiebot.consent.preferences),
        security_storage: 'granted'
      });
    }
    window.dataLayer = window.dataLayer || [];
    CATEGORIES.forEach(function (category) {
      if (Cookiebot.consent[category]) {
        window.dataLayer.push({event: 'cookie_consent_' + category});
      }
    });
    window.dataLayer.push({event: 'cookie_consent_update'});
  }

  function allowed(element) {
    var categories = String(element.getAttribute('data-cookieconsent') || '').split(',').map(function (category) {
      return category.trim().toLowerCase();
    }).filter(Boolean);
    if (!categories.length || categories.indexOf('ignore') !== -1) {
      return false;
    }
    return categories.every(function (category) {
      return category === 'necessary' || Cookiebot.consent[category] === true;
    });
  }

  function runScripts() {
    if (!Cookiebot.hasResponse) {
      return;
    }
    var scripts = document.querySelectorAll('script[type="text/plain"][data-cookieconsent]');
    Array.prototype.forEach.call(scripts, function (blocked) {
      if (!allowed(blocked) || !blocked.parentNode) {
        return;
      }
      var script = document.createElement('script');
      Array.prototype.forEach.call(blocked.attributes, function (attribute) {
        if (attribute.name !== 'type') {
          script.setAttribute(attribute.name, attribute.value);
        }
      });
      script.type = 'text/javascript';
      if (!blocked.src) {
        script.text = blocked.text;
      }
      blocked.parentNode.replaceChild(script, blocked);
    });
    var frames = document.querySelectorAll('[data-cookieblock-src]');
    Array.prototype.forEach.call(frames, function (element) {
      if (allowed(element)) {
        element.setAttribute('src', element.getAttribute('data-cookieblock-src'));
        element.removeAttribute('data-cookieblock-src');
      }
    });
    CATEGORIES.forEach(function (category) {
      var on = Cookiebot.consent[category];
      Array.prototype.forEach.call(document.querySelectorAll('.cookieconsent-optin-' + category), function (element) {
        element.style.display = on ? '' : 'none';
      });
      Array.prototype.forEach.call(document.querySelectorAll('.cookieconsent-optout-' + category), function (element) {
        element.style.display = on ? 'none' : '';
      });
    });
    emit('CookiebotOnTagsExecuted');
  }

  function announce(decision) {
    emit('CookiebotOnConsentReady');
    emit('CookiebotOnLoad');
    emit(Cookiebot.consented ? 'CookiebotOnAccept' : 'CookiebotOnDecline');
    consentMode();
    if (decision) {
      runScripts();
    } else if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', runScripts);
    } else {
      runScripts();
    }
  }

  function submit(choice) {
    var consent = {
      preferences: choice.preferences,
      statistics: choice.statistics,
      marketing: choice.marketing,
      stamp: newStamp(),
      method: 'explicit',
      utc: Date.now()
    };
    writeCookie(consent);
    apply(consent);
    hideDialog();
    announce(true);
  }

  function checkbox(id, label, checked, disabled) {
    return '<label for="' + id + '" style="margin-right:16px;white-space:nowrap">'
      + '<input type="checkbox" id="' + id + '"' + (checked ? ' checked' : '') + (disabled ? ' disabled' : '') + '> '
      + label + '</label>';
  }

  function button(id, label) {
    return '<button type="button" id="' + id + '" style="margin:4px 0 4px 8px;padding:8px 16px;cursor:pointer">'
      + label + '</button>';
  }

  function buildDialog() {
    var element = document.createElement('div');
    element.id = 'CybotCookiebotDialog';
    element.setAttribute('name', 'CybotCookiebotDialog');
    element.setAttribute('role', 'dialog');
    element.setAttribute('aria-modal', 'false');
    element.setAttribute('aria-labelledby', 'CybotCookiebotDialogBodyContentTitle');
    element.setAttribute('lang', culture);
    element.setAttribute('data-template', 'autotest');
    element.setAttribute('data-autotest-mock', 'cookiebot');
    element.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:2147483631;background:#fff;color:#141414;'
      + 'box-shadow:0 -2px 10px rgba(0,0,0,.2);padding:12px 16px;font:14px/1.4 Arial,sans-serif;display:none';
    element.innerHTML = '<div id="CybotCookiebotDialogBody">'
      + '<h2 id="CybotCookiebotDialogBodyContentTitle" style="font-size:16px;margin:0 0 4px">' + text[0] + '</h2>'
      + '<div id="CybotCookiebotDialogBodyContentText" style="margin-bottom:8px">' + text[1] + '</div>'
      + '<div id="CybotCookiebotDialogBodyLevelWrapper" style="margin-bottom:4px">'
      + checkbox('CybotCookiebotDialogBodyLevelButtonNecessary', text[2], true, true)
      + checkbox('CybotCookiebotDialogBodyLevelButtonPreferences', text[3], false, false)
      + checkbox('CybotCookiebotDialogBodyLevelButtonStatistics', text[4], false, false)
      + checkbox('CybotCookiebotDialogBodyLevelButtonMarketing', text[5], false, false)
      + '</div></div>'
      + '<div id="CybotCookiebotDialogFooter" style="text-align:right">'
      + button('CybotCookiebotDialogBodyButtonDecline', text[6])
      + button('CybotCookiebotDialogBodyLevelButtonLevelOptinAllowallSelection', text[7])
      + button('CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll', text[8])
      + '</div>';
    element.querySelector('#CybotCookiebotDialogBodyButtonDecline').addEventListener('click', function () {
      submit({preferences: false, statistics: false, marketing: false});
    });
    element.querySelector('#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll').addEventListener('click', function () {
      submit({preferences: true, statistics: true, marketing: true});
    });
    element.querySelector('#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowallSelection').addEventListener('click', function () {
      submit({
        preferences: element.querySelector('#CybotCookiebotDialogBodyLevelButtonPreferences').checked,
        statistics: element.querySelector('#CybotCookiebotDialogBodyLevelButtonStatistics').checked,
        marketing: element.querySelector('#CybotCookiebotDialogBodyLevelButtonMarketing').checked
      });
    });
    return element;
  }

  function showDialog() {
    if (!configured) {
      return;
    }
    var open = function () {
      if (!dialog) {
        dialog = buildDialog();
        document.body.appendChild(dialog);
        emit('CookiebotOnDialogInit');
      }
      CATEGORIES.forEach(function (category) {
        var name = category.charAt(0).toUpperCase() + category.substring(1);
        dialog.querySelector('#CybotCookiebotDialogBodyLevelButton' + name).checked = !!Cookiebot.consent[category];
      });
      dialog.style.display = 'block';
      dialog.classList.add('CybotCookiebotDialogActive');
      emit('CookiebotOnDialogDisplay');
    };
    if (document.body) {
      open();
    } else {
      document.addEventListener('DOMContentLoaded', open);
    }
  }

  function hideDialog() {
    if (dialog) {
      dialog.style.display = 'none';
      dialog.classList.remove('CybotCookiebotDialogActive');
    }
  }

  function start() {
    var stored = readCookie();
    if (stored) {
      apply(stored);
      announce(false);
    } else {
      showDialog();
    }
  }

  if (!cbid) {
    if (window.console) {
      window.console.error('Cookiebot (autotest mock): the script tag has no data-cbid');
    }
    return;
  }
  Cookiebot.getScript('https://consent.cookiebot.com/' + encodeURIComponent(cbid) + '/cc.js?renew=false&referer='
    + encodeURIComponent(location.hostname) + '&dnt=false&init=false&culture=' + culture.toUpperCase(), true);
})();

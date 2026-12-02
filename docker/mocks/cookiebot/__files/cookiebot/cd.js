/*
 * Cookiebot cookie declaration (cd.js) - autotest shim served by the outside-service mock (setup docker/mocks/cookiebot).
 * Renders after <script id="CookieDeclaration"> a declaration with Cookiebot's ids: #CookieDeclarationUserStatusPanel
 * (the visitor's current consent: #CookieDeclarationUserStatusLabelOn / ...LabelOff / ...LabelOnlyNecessary,
 * #CookieDeclarationConsentIdAndDate), #CookieDeclarationChangeConsentChange (Cookiebot.renew()) and
 * #CookieDeclarationChangeConsentWithdraw (Cookiebot.withdraw()), plus one .CookieDeclarationType block per category.
 */
(function () {
  'use strict';

  var tag = document.getElementById('CookieDeclaration');
  if (!tag || document.getElementById('CookieDeclarationUserStatusPanel')) {
    return;
  }
  var culture = String(tag.getAttribute('data-culture') || document.documentElement.lang || 'en').toLowerCase().substring(0, 2);
  var TEXTS = {
    en: ['Your current state:', 'Allow all cookies.', 'Necessary cookies only.', 'No consent given.', 'Change your consent', 'Withdraw your consent', 'Your consent ID:', 'Necessary', 'Preferences', 'Statistics', 'Marketing'],
    lt: ['Jūsų dabartinis pasirinkimas:', 'Leisti visus slapukus.', 'Tik būtini slapukai.', 'Sutikimas neduotas.', 'Keisti sutikimą', 'Atšaukti sutikimą', 'Jūsų sutikimo ID:', 'Būtini', 'Nuostatos', 'Statistika', 'Rinkodara'],
    lv: ['Jūsu pašreizējā izvēle:', 'Atļaut visas sīkdatnes.', 'Tikai nepieciešamās sīkdatnes.', 'Piekrišana nav dota.', 'Mainīt piekrišanu', 'Atsaukt piekrišanu', 'Jūsu piekrišanas ID:', 'Nepieciešamās', 'Preferences', 'Statistika', 'Mārketings'],
    et: ['Teie praegune valik:', 'Luba kõik küpsised.', 'Ainult vajalikud küpsised.', 'Nõusolekut pole antud.', 'Muuda nõusolekut', 'Võta nõusolek tagasi', 'Teie nõusoleku ID:', 'Vajalik', 'Eelistused', 'Statistika', 'Turundus'],
    ru: ['Ваш текущий выбор:', 'Разрешить все файлы cookie.', 'Только необходимые файлы cookie.', 'Согласие не дано.', 'Изменить согласие', 'Отозвать согласие', 'ID вашего согласия:', 'Необходимые', 'Предпочтения', 'Статистика', 'Маркетинг']
  };
  var text = TEXTS[culture] || TEXTS.en;
  var CATEGORIES = [['necessary', text[7]], ['preferences', text[8]], ['statistics', text[9]], ['marketing', text[10]]];

  var declaration = document.createElement('div');
  declaration.className = 'CookieDeclaration';
  declaration.setAttribute('lang', culture);
  declaration.setAttribute('dir', 'ltr');
  declaration.setAttribute('data-autotest-mock', 'cookiebot');
  declaration.innerHTML = '<p class="CookieDeclarationDialogText">Cookie declaration (autotest mock)</p>'
    + '<div id="CookieDeclarationUserStatusPanel">'
    + '<div id="CookieDeclarationUserStatusLabel">' + text[0] + ' <span id="CookieDeclarationUserStatusLabelOn" style="display:none">'
    + text[1] + '</span><span id="CookieDeclarationUserStatusLabelOnlyNecessary" style="display:none">' + text[2]
    + '</span><span id="CookieDeclarationUserStatusLabelOff" style="display:none">' + text[3] + '</span></div>'
    + '<div id="CookieDeclarationConsentIdAndDate"></div>'
    + '<div id="CookieDeclarationChangeConsent"><a id="CookieDeclarationChangeConsentChange" href="javascript:void(0)">'
    + text[4] + '</a> | <a id="CookieDeclarationChangeConsentWithdraw" href="javascript:void(0)">' + text[5] + '</a></div>'
    + '</div>'
    + CATEGORIES.map(function (category) {
      return '<div class="CookieDeclarationType" data-category="' + category[0] + '"><p class="CookieDeclarationTypeHeader">'
        + category[1] + '</p></div>';
    }).join('');
  tag.parentNode.insertBefore(declaration, tag.nextSibling);

  function refresh() {
    var cookiebot = window.Cookiebot;
    var consent = cookiebot && cookiebot.hasResponse ? cookiebot.consent : null;
    var all = consent && consent.preferences && consent.statistics && consent.marketing;
    var necessaryOnly = consent && !consent.preferences && !consent.statistics && !consent.marketing;
    declaration.querySelector('#CookieDeclarationUserStatusLabelOn').style.display = consent && !necessaryOnly ? '' : 'none';
    declaration.querySelector('#CookieDeclarationUserStatusLabelOnlyNecessary').style.display = necessaryOnly ? '' : 'none';
    declaration.querySelector('#CookieDeclarationUserStatusLabelOff').style.display = consent ? 'none' : '';
    declaration.querySelector('#CookieDeclarationUserStatusLabelOn').textContent = all ? text[1]
      : CATEGORIES.filter(function (category) {
        return consent && consent[category[0]];
      }).map(function (category) {
        return category[1];
      }).join(', ') + '.';
    declaration.querySelector('#CookieDeclarationConsentIdAndDate').textContent = consent ? text[6] + ' ' + consent.stamp : '';
    declaration.querySelector('#CookieDeclarationChangeConsentWithdraw').style.display = consent && !necessaryOnly ? '' : 'none';
  }

  declaration.querySelector('#CookieDeclarationChangeConsentChange').addEventListener('click', function () {
    if (window.Cookiebot) {
      window.Cookiebot.renew();
    }
  });
  declaration.querySelector('#CookieDeclarationChangeConsentWithdraw').addEventListener('click', function () {
    if (window.Cookiebot) {
      window.Cookiebot.withdraw();
    }
  });
  ['CookiebotOnConsentReady', 'CookiebotOnAccept', 'CookiebotOnDecline'].forEach(function (name) {
    window.addEventListener(name, refresh);
  });
  refresh();
})();

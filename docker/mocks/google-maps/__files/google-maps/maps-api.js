/*
 * Google Maps JavaScript API, Places library - autotest shim served by the outside-service mock
 * (setup docker/mocks/google-maps). Not Google's code: only what a shop's address autocomplete uses -
 * google.maps.places.Autocomplete (addListener('place_changed'), getPlace, setComponentRestrictions, setFields,
 * setOptions, setTypes), google.maps.event (addListener, clearInstanceListeners, clearListeners, trigger), the
 * loader's callback= and window.gm_authFailure. The suggestions come from the mock's Places web service stubs
 * (/maps/api/place/autocomplete/json and /maps/api/place/details/json), so a test switches them with the
 * google-maps scenario and sees every lookup in the request journal. The list is Google's markup: .pac-container,
 * .pac-item (plus a stable id mock-google-places-<place_id>), .pac-item-selected, .pac-item-query, .pac-matched.
 * A REQUEST_DENIED answer does what Maps does with a rejected key: the fields are disabled with the error
 * placeholder and class gm-err-autocomplete, then window.gm_authFailure() runs.
 */
(function () {
  'use strict';

  if (window.google && window.google.maps && window.google.maps.places && window.google.maps.places.Autocomplete) {
    return;
  }

  var loader = (function () {
    var scripts = document.getElementsByTagName('script');
    for (var i = scripts.length - 1; i >= 0; i--) {
      if (/^https:\/\/maps\.googleapis\.com\/maps\/api\/js\?/.test(scripts[i].src || '')) {
        return scripts[i];
      }
    }
    return null;
  })();
  var params = loader ? new URL(loader.src).searchParams : new URLSearchParams('');
  var KEY = params.get('key') || '';
  var LANGUAGE = params.get('language') || '';
  var PLACES = 'https://maps.googleapis.com/maps/api/place/';
  var ERROR_PLACEHOLDER = 'Oops! Something went wrong.';
  var ERROR_ICON = 'url("data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 width=%2716%27 height=%2716%27%3E%3Ccircle cx=%278%27 cy=%278%27 r=%277%27 fill=%27%23d93025%27/%3E%3C/svg%3E")';
  var authFailed = false;
  var widgets = [];

  function addStyle() {
    var style = document.createElement('style');
    style.setAttribute('data-autotest-mock', 'google-maps');
    style.textContent = '.pac-container{position:absolute;z-index:1000;background:#fff;border-top:1px solid #d9d9d9;'
      + 'box-shadow:0 2px 6px rgba(0,0,0,.3);box-sizing:border-box;font-family:Arial,sans-serif;overflow:hidden}'
      + '.pac-item{cursor:pointer;padding:0 4px;line-height:30px;border-top:1px solid #e6e6e6;font-size:11px;color:#515151;'
      + 'white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.pac-item:first-child{border-top:0}'
      + '.pac-item:hover,.pac-item-selected{background:#ebf2fe}.pac-item-query{font-size:13px;padding-right:3px;color:#000}'
      + '.pac-matched{font-weight:700}';
    (document.head || document.documentElement).appendChild(style);
  }

  function MVCObject() {
    this.__listeners = {};
  }

  MVCObject.prototype.addListener = function (name, handler) {
    var list = this.__listeners[name] = this.__listeners[name] || [];
    list.push(handler);
    return {
      remove: function () {
        var index = list.indexOf(handler);
        if (index !== -1) {
          list.splice(index, 1);
        }
      }
    };
  };

  function trigger(target, name) {
    var args = Array.prototype.slice.call(arguments, 2);
    var list = target && target.__listeners && target.__listeners[name];
    (list || []).slice().forEach(function (handler) {
      handler.apply(target, args);
    });
  }

  function query(values) {
    var search = new URLSearchParams();
    Object.keys(values).forEach(function (name) {
      if (values[name] !== undefined && values[name] !== null && values[name] !== '') {
        search.append(name, values[name]);
      }
    });
    return search.toString();
  }

  function getJson(url) {
    return fetch(url, {credentials: 'omit'}).then(function (response) {
      return response.json();
    });
  }

  function authFailure() {
    if (authFailed) {
      return;
    }
    authFailed = true;
    widgets.forEach(function (widget) {
      widget.hide();
      widget.input.disabled = true;
      widget.input.placeholder = ERROR_PLACEHOLDER;
      widget.input.style.backgroundImage = ERROR_ICON;
      widget.input.classList.add('gm-err-autocomplete');
    });
    if (window.console) {
      window.console.error('Google Maps JavaScript API error: ApiNotActivatedMapError (autotest mock: the Places '
        + 'service answered REQUEST_DENIED)');
    }
    if (typeof window.gm_authFailure === 'function') {
      window.gm_authFailure();
    }
  }

  function Autocomplete(input, options) {
    MVCObject.call(this);
    var self = this;
    this.input = input;
    this.options = options || {};
    this.place = undefined;
    this.predictions = [];
    this.active = -1;
    this.sequence = 0;
    this.timer = null;
    this.container = document.createElement('div');
    this.container.className = 'pac-container pac-logo';
    this.container.setAttribute('data-autotest-mock', 'google-maps');
    this.container.style.display = 'none';
    document.body.appendChild(this.container);
    input.setAttribute('autocomplete', 'off');
    input.addEventListener('input', function () {
      self.schedule();
    });
    input.addEventListener('keydown', function (event) {
      self.keydown(event);
    });
    input.addEventListener('blur', function () {
      setTimeout(function () {
        self.hide();
      }, 150);
    });
    widgets.push(this);
  }

  Autocomplete.prototype = Object.create(MVCObject.prototype);
  Autocomplete.prototype.constructor = Autocomplete;

  Autocomplete.prototype.getPlace = function () {
    return this.place;
  };

  Autocomplete.prototype.setComponentRestrictions = function (restrictions) {
    this.options.componentRestrictions = restrictions || {};
  };

  Autocomplete.prototype.setFields = function (fields) {
    this.options.fields = fields;
  };

  Autocomplete.prototype.setTypes = function (types) {
    this.options.types = types;
  };

  Autocomplete.prototype.setOptions = function (options) {
    Object.keys(options || {}).forEach(function (name) {
      this.options[name] = options[name];
    }, this);
  };

  Autocomplete.prototype.getBounds = function () {
    return undefined;
  };

  Autocomplete.prototype.setBounds = function () {
  };

  Autocomplete.prototype.bindTo = function () {
  };

  Autocomplete.prototype.schedule = function () {
    var self = this;
    clearTimeout(this.timer);
    this.timer = setTimeout(function () {
      self.request();
    }, 150);
  };

  Autocomplete.prototype.request = function () {
    var self = this;
    var value = String(this.input.value || '').trim();
    var sequence = ++this.sequence;
    if (authFailed || value === '') {
      this.render([], value);
      return;
    }
    var countries = (this.options.componentRestrictions || {}).country;
    countries = countries ? [].concat(countries) : [];
    var url = PLACES + 'autocomplete/json?' + query({
      input: value,
      key: KEY,
      language: LANGUAGE,
      types: (this.options.types || []).join('|'),
      components: countries.map(function (country) {
        return 'country:' + String(country).toLowerCase();
      }).join('|')
    });
    getJson(url).then(function (data) {
      if (sequence !== self.sequence) {
        return;
      }
      if (data && data.status === 'REQUEST_DENIED') {
        authFailure();
        return;
      }
      self.render(data && data.status === 'OK' ? (data.predictions || []) : [], value);
    }).catch(function () {
      if (sequence === self.sequence) {
        self.render([], value);
      }
    });
  };

  Autocomplete.prototype.render = function (predictions, typed) {
    var self = this;
    this.predictions = predictions;
    this.active = -1;
    this.container.innerHTML = '';
    predictions.forEach(function (prediction, index) {
      var formatting = prediction.structured_formatting || {};
      var main = formatting.main_text || prediction.description || '';
      var item = document.createElement('div');
      item.className = 'pac-item';
      item.id = 'mock-google-places-' + prediction.place_id;
      item.setAttribute('data-place-id', prediction.place_id);
      var icon = document.createElement('span');
      icon.className = 'pac-icon pac-icon-marker';
      var itemQuery = document.createElement('span');
      itemQuery.className = 'pac-item-query';
      var matchLength = typed && main.toLowerCase().indexOf(typed.toLowerCase()) === 0 ? typed.length : 0;
      var matched = document.createElement('span');
      matched.className = 'pac-matched';
      matched.textContent = main.substring(0, matchLength);
      itemQuery.appendChild(matched);
      itemQuery.appendChild(document.createTextNode(main.substring(matchLength)));
      var secondary = document.createElement('span');
      secondary.textContent = formatting.secondary_text || '';
      item.appendChild(icon);
      item.appendChild(itemQuery);
      item.appendChild(secondary);
      item.addEventListener('mousedown', function (event) {
        event.preventDefault();
        self.select(index);
      });
      item.addEventListener('mouseover', function () {
        self.highlight(index);
      });
      self.container.appendChild(item);
    });
    if (predictions.length) {
      this.show();
    } else {
      this.hide();
    }
  };

  Autocomplete.prototype.show = function () {
    var rect = this.input.getBoundingClientRect();
    this.container.style.left = (rect.left + window.pageXOffset) + 'px';
    this.container.style.top = (rect.bottom + window.pageYOffset) + 'px';
    this.container.style.width = rect.width + 'px';
    this.container.style.display = 'block';
  };

  Autocomplete.prototype.hide = function () {
    this.container.style.display = 'none';
    this.container.innerHTML = '';
    this.predictions = [];
    this.active = -1;
  };

  Autocomplete.prototype.highlight = function (index) {
    var items = this.container.querySelectorAll('.pac-item');
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle('pac-item-selected', i === index);
    }
    this.active = index;
  };

  Autocomplete.prototype.keydown = function (event) {
    if (!this.predictions.length || this.container.style.display === 'none') {
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      var count = this.predictions.length;
      var next = event.key === 'ArrowDown' ? this.active + 1 : this.active - 1;
      this.highlight(next < 0 ? count - 1 : next % count);
    } else if (event.key === 'Enter' && this.active !== -1) {
      event.preventDefault();
      this.select(this.active);
    } else if (event.key === 'Escape') {
      this.hide();
    }
  };

  Autocomplete.prototype.select = function (index) {
    var self = this;
    var prediction = this.predictions[index];
    if (!prediction) {
      return;
    }
    this.input.value = prediction.description;
    this.hide();
    var url = PLACES + 'details/json?' + query({
      place_id: prediction.place_id,
      key: KEY,
      language: LANGUAGE,
      fields: (this.options.fields || []).join(',')
    });
    var fallback = {name: prediction.description};
    getJson(url).then(function (data) {
      if (data && data.status === 'REQUEST_DENIED') {
        authFailure();
        return;
      }
      self.place = data && data.status === 'OK' && data.result ? data.result : fallback;
      trigger(self, 'place_changed');
    }).catch(function () {
      self.place = fallback;
      trigger(self, 'place_changed');
    });
  };

  var maps = window.google && window.google.maps ? window.google.maps : {};
  maps.version = 'autotest';
  maps.MVCObject = MVCObject;
  maps.event = {
    addListener: function (target, name, handler) {
      return target.addListener(name, handler);
    },
    addDomListener: function (target, name, handler) {
      target.addEventListener(name, handler);
      return {
        remove: function () {
          target.removeEventListener(name, handler);
        }
      };
    },
    clearInstanceListeners: function (target) {
      if (target && target.__listeners) {
        target.__listeners = {};
      }
    },
    clearListeners: function (target, name) {
      if (target && target.__listeners) {
        delete target.__listeners[name];
      }
    },
    removeListener: function (listener) {
      if (listener && listener.remove) {
        listener.remove();
      }
    },
    trigger: trigger
  };
  maps.places = {Autocomplete: Autocomplete};
  window.google = window.google || {};
  window.google.maps = maps;

  function ready() {
    addStyle();
    var callback = params.get('callback');
    if (callback && typeof window[callback] === 'function') {
      window[callback]();
    }
  }

  if (document.body) {
    setTimeout(ready, 0);
  } else {
    document.addEventListener('DOMContentLoaded', ready);
  }
})();

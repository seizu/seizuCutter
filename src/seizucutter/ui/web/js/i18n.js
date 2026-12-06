// Translations: t(key, params), tk(key) marks a key for the test without translating it.
(function () {
  "use strict";
  // Which languages exist is read by the session from the folder i18n (get_state: languages).
  const DEFAULT_LANG = "de";
  const dictionaries = {};
  let current = "de";

  function format(text, params) {
    if (!params) return text;
    return text.replace(/\{(\w+)\}/g, (m, name) => (name in params ? String(params[name]) : m));
  }

  function t(key, params) {
    const dict = dictionaries[current];
    if (dict && key in dict) return format(dict[key], params);
    // Before the language file is loaded the key is a placeholder, use() sets the texts again
    if (dict) console.warn("Text fehlt:", current, key);
    return key;
  }

  // Returns the key unchanged. For keys in tables that are translated later with t().
  function tk(key) { return key; }

  async function fetchDictionary(lang) {
    if (!dictionaries[lang]) {
      const response = await fetch("i18n/" + encodeURIComponent(lang) + ".json");
      if (!response.ok) throw new Error("language file " + lang + " not readable");
      dictionaries[lang] = await response.json();
    }
  }

  // Loads the language. If its file is missing or broken, the default language applies.
  async function load(lang) {
    if (typeof lang !== "string" || !/^[a-z]{2,3}(-[A-Z]{2})?$/.test(lang)) lang = DEFAULT_LANG;
    try {
      await fetchDictionary(lang);
    } catch (err) {
      if (lang === DEFAULT_LANG) throw err;
      console.warn(err.message, "Using the default language.");
      lang = DEFAULT_LANG;
      await fetchDictionary(lang);
    }
    return lang;
  }

  // Sets the language and all texts with data-i18n, data-i18n-title, data-i18n-placeholder and data-i18n-aria-label again.
  async function use(lang) {
    current = await load(lang);
    document.documentElement.lang = current;
    apply(document);
    return current;
  }

  function apply(root) {
    for (const el of root.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);
    for (const el of root.querySelectorAll("[data-i18n-title]")) el.title = t(el.dataset.i18nTitle);
    for (const el of root.querySelectorAll("[data-i18n-placeholder]")) el.placeholder = t(el.dataset.i18nPlaceholder);
    for (const el of root.querySelectorAll("[data-i18n-aria-label]")) el.setAttribute("aria-label", t(el.dataset.i18nAriaLabel));
  }

  window.t = t;
  window.tk = tk;
  window.i18n = { DEFAULT_LANG, use, apply, get lang() { return current; } };
})();

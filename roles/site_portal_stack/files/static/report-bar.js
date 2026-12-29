// Hosted reports have their own page scripts, colour controls and section navigation.
(() => {
  "use strict";
  const bar = document.querySelector(".rb-appbar");
  if (!bar) return;
  if (self !== top) { bar.hidden = true; return; }

  for (const button of bar.querySelectorAll("button[aria-expanded]")) {
    const menu = bar.querySelector(button.matches(".b-user") ? ".b-usermenu" : ".nav-dd-menu");
    function toggle(open) {
      menu.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
    }
    button.addEventListener("click", () => toggle(menu.hidden));
    function outside(e) {
      if (!button.contains(e.target) && !menu.contains(e.target)) toggle(false);
    }
    document.addEventListener("click", outside);
    document.addEventListener("focusin", outside);
    document.addEventListener("keydown", e => {
      if (e.key === "Escape" && !menu.hidden) { toggle(false); button.focus(); }
    });
  }

  const root = document.documentElement, look = bar.querySelector("#look");
  const theme = bar.querySelector("#rb-theme"), original = document.getElementById("theme");
  function sync() {
    look.value = root.dataset.skin || root.dataset.skinDefault || look.value;
    for (const input of theme.querySelectorAll("input")) input.checked = input.value === (root.dataset.theme || "auto");
  }
  function save(key, value) {
    try {
      if (value) localStorage.setItem(key, value);
      else localStorage.removeItem(key);
    } catch (e) { /* Page only. */ }
  }
  // Older published pages may have no report script to restore these choices.
  try {
    const saved = new URLSearchParams(location.search).get("look") || localStorage.getItem("site-portal-look");
    if (Array.from(look.options).some(option => option.value === saved)) root.dataset.skin = saved;
    const colour = localStorage.getItem("site-report-theme");
    if (colour === "light" || colour === "dark") root.dataset.theme = colour;
  } catch (e) { /* Keep the site defaults. */ }
  look.addEventListener("change", () => {
    root.dataset.skin = look.value;
    save("site-portal-look", look.value === root.dataset.skinDefault ? "" : look.value);
  });
  theme.addEventListener("change", e => {
    const value = e.target.value;
    const radio = original && original.querySelector('input[value="' + value + '"]');
    if (radio && !radio.checked) {
      radio.checked = true;
      radio.dispatchEvent(new Event("change", {bubbles:true}));
    }
    if (value === "auto") delete root.dataset.theme;
    else root.dataset.theme = value;
    save("site-report-theme", value === "auto" ? "" : value);
  });
  new MutationObserver(sync).observe(root, {attributes:true, attributeFilter:["data-theme", "data-skin"]});
  sync();
})();

// Run with node tests/portal/demands_search_probe.js from the repo root.
const assert = require("node:assert/strict");
const source = require("node:fs").readFileSync("roles/site_portal_stack/files/static/demands.js", "utf8");
const handlers = {};
const app = {
  getAttribute() { return ""; },
  addEventListener(event, handler) { handlers[event] ??= handler; }
};
const context = {
  URLSearchParams,
  document: {getElementById: id => id === "demands-app" ? app : null, querySelector: () => null, addEventListener() {}},
  window: {addEventListener() {}},
  location: {search: "?page=1&size=25"}
};
// Exercise the client handlers without fetching data or rendering a full page.
require("node:vm").runInNewContext(source.slice(0, source.lastIndexOf("  readRouteFromLocation();")) + `
  updateList = function () {};
  closeMenu = function () { return {focus: function () {}}; };
  Object.assign(globalThis, {state, readRouteFromLocation, queryParams, handleAction, boardHtml, facetName});
})();`, context);
const {state, readRouteFromLocation, queryParams, handleAction, boardHtml, facetName} = context;
for (const value of ["COMPLETED", "Completed", "completed", "CANCELED"]) {
  readRouteFromLocation();
  state.facets = {};
  state.stageView = "servicenow_only";
  state.snStates = [value];
  state.lanes = state.facets.sn_state = [{value, count: 1}];
  assert.match(boardHtml([]), /dm-fold/);
  handlers.change({target: {dataset: {field: "sn_state"}, checked: true, value}});
  assert.equal(queryParams(true).get("sn_state"), value);
  assert.equal(queryParams(true).has("open"), false);
  handleAction("toggle-open");
  assert.equal(queryParams(true).has("sn_state"), false);
  handleAction("only/sn_state/0");
  assert.equal(queryParams(true).has("open"), false);
}
assert.equal(facetName("ea_lead", "none"), "none");
assert.equal(facetName("ea_lead", "__none__"), "No EA lead");
state.picks.ea_lead = ["__none__"];
for (const api of [true, false]) assert.equal(queryParams(api).get("ea_lead"), "__none__");
console.log("PASS - demands stage and lead filters");

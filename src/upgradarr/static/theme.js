// Remembers the chosen theme in this browser.
(function () {
  var KEY = "upgradarr-theme";
  var saved = null;
  try { saved = window.localStorage.getItem(KEY); } catch (e) { saved = null; }
  if (saved) { document.documentElement.setAttribute("data-theme", saved); }
  document.addEventListener("DOMContentLoaded", function () {
    var select = document.getElementById("theme-select");
    if (!select) { return; }
    var known = Array.prototype.some.call(select.options, function (o) { return o.value === saved; });
    select.value = known ? saved : "gold";
    document.documentElement.setAttribute("data-theme", select.value);
    select.addEventListener("change", function () {
      document.documentElement.setAttribute("data-theme", select.value);
      try { window.localStorage.setItem(KEY, select.value); } catch (e) { /* private mode: not remembered */ }
    });
  });
})();

// Settings: show the slider's number as it moves.
document.addEventListener("input", function (event) {
  if (event.target.hasAttribute && event.target.hasAttribute("data-percent")) {
    document.getElementById("bitrate-now").textContent = event.target.value;
  }
});

// Waiting list: “Tick all”.
document.addEventListener("change", function (event) {
  if (event.target.hasAttribute && event.target.hasAttribute("data-tick-all")) {
    document.querySelectorAll('input[name="pick"]').forEach(function (box) {
      box.checked = event.target.checked && !box.closest("[data-text]").hidden;
    });
  }
});

// Search the lists as you type (every word must appear) and show all, only films or only TV. A
// download hidden either way is un-ticked, so nothing you cannot see is ever rejected.
var kindChosen = "";
try { kindChosen = localStorage.getItem("upgradarr-kind") || ""; } catch (e) {}

function filterLists() {
  var search = document.querySelector("[data-find]");
  if (!search) return;
  var words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
  var shown = 0, total = 0;
  document.querySelectorAll("[data-text]").forEach(function (item) {
    var text = item.getAttribute("data-text").toLowerCase();
    var rightKind = !kindChosen || item.getAttribute("data-kind") === kindChosen;
    item.hidden = !(rightKind && words.every(function (word) { return text.indexOf(word) >= 0; }));
    if (item.hidden) item.querySelectorAll('input[name="pick"]').forEach(function (box) { box.checked = false; });
    if (item.classList.contains("held")) { total += 1; if (!item.hidden) shown += 1; }
  });
  document.querySelector("[data-found]").textContent = (words.length || kindChosen) && total ? shown + " of " + total + " waiting shown" : "";
  document.querySelectorAll("[data-kind-pick]").forEach(function (button) {
    button.setAttribute("aria-pressed", button.getAttribute("data-kind-pick") === kindChosen ? "true" : "false");
  });
}

document.addEventListener("input", function (event) {
  if (event.target.hasAttribute && event.target.hasAttribute("data-find")) filterLists();
});
document.addEventListener("click", function (event) {
  if (!event.target.hasAttribute || !event.target.hasAttribute("data-kind-pick")) return;
  kindChosen = event.target.getAttribute("data-kind-pick");
  try { localStorage.setItem("upgradarr-kind", kindChosen); } catch (e) {}
  filterLists();
});
document.addEventListener("DOMContentLoaded", filterLists);

// Choosing a series or season shows it at once. The season list belongs to one series, so a new
// series starts again at "All seasons".
document.addEventListener("change", function (event) {
  var box = event.target;
  if (!box.hasAttribute || !box.hasAttribute("data-autosubmit")) return;
  if (box.name === "series" && box.form.elements.season) box.form.elements.season.value = "";
  box.form.submit();
});

// The buttons that act on every ticked download ask once, saying how many, before anything is sent.
document.addEventListener("submit", function (event) {
  var button = event.submitter;
  if (event.target.id !== "picked" || !button) return;
  var boxes = document.querySelectorAll('input[name="pick"]:checked');
  var worse = 0;
  boxes.forEach(function (box) { if (box.hasAttribute("data-not-upgrade")) worse += 1; });
  var question = button.getAttribute("data-ask").split("{n}").join(boxes.length + (boxes.length === 1 ? " download" : " downloads"));
  if (button.value === "import" && worse) question += " " + worse + " of them are NOT rated as upgrades.";
  if (!boxes.length) { event.preventDefault(); window.alert("Tick at least one download first."); return; }
  if (!window.confirm(question)) { event.preventDefault(); return; }
  event.target.querySelector('input[name="sure"]').value = "1";
});

// A button that deletes something asks first.
document.addEventListener("submit", function (event) {
  var button = event.submitter;
  if (button && button.hasAttribute("data-confirm") && !window.confirm(button.getAttribute("data-confirm"))) event.preventDefault();
});

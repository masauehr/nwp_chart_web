// 時間高度断面図ビューア。画像規則: output/{model}/{init}/th/{地点ID}.png、一覧は output/manifest.json の各初期値の th.points
// 相対パスで読む（GitHub Pages のサブパスでも動くように）。
(function () {
  "use strict";
  var OUT = "output/";
  var $ = function (id) { return document.getElementById(id); };
  var M = null, state = { model: "", init: "", point: "" };

  function qs() {
    var o = {};
    location.hash.replace(/^#/, "").split("&").forEach(function (kv) {
      var p = kv.split("="); if (p[0]) o[p[0]] = decodeURIComponent(p[1] || "");
    });
    return o;
  }
  function saveHash() {
    location.hash = "model=" + state.model + "&init=" + state.init + "&point=" + state.point;
  }
  // th を持つモデル・初期値だけを選択肢にする
  function thInits(model) {
    return ((M.models[model] || {}).inits || []).filter(function (i) { return i.th && i.th.points && i.th.points.length; });
  }
  function fill(sel, items, cur) {
    sel.innerHTML = "";
    items.forEach(function (it) {
      var o = document.createElement("option"); o.value = it[0]; o.textContent = it[1];
      if (it[0] === cur) o.selected = true; sel.appendChild(o);
    });
  }
  function initText(s) { return s.slice(0, 4) + "-" + s.slice(4, 6) + "-" + s.slice(6, 8) + " " + s.slice(8) + "Z"; }

  function render() {
    var inits = thInits(state.model);
    var ent = inits.filter(function (i) { return i.init === state.init; })[0] || inits[0];
    if (!ent) { $("thImg").removeAttribute("src"); $("thNote").textContent = "このモデルに時間高度断面図はまだありません。"; return; }
    state.init = ent.init;
    fill($("thInit"), inits.map(function (i) { return [i.init, initText(i.init)]; }), state.init);
    var pts = ent.th.points;
    if (!pts.some(function (p) { return p.id === state.point; })) state.point = pts.some(function (p) { return p.id === "naha"; }) ? "naha" : pts[0].id;
    var box = $("thPoints"); box.innerHTML = "";
    pts.forEach(function (p) {
      var b = document.createElement("button"); b.textContent = p.label;
      if (p.id === state.point) b.className = "on";
      b.onclick = function () { state.point = p.id; render(); };
      box.appendChild(b);
    });
    var cur = pts.filter(function (p) { return p.id === state.point; })[0];
    $("thImg").src = OUT + state.model + "/" + state.init + "/th/" + state.point + ".png";
    $("thNote").textContent = cur.label + "（" + cur.lat.toFixed(2) + "N, " + cur.lon.toFixed(2) + "E）　予報 FT0〜" + (ent.th.ft_max || "?") + "h";
    saveHash();
  }

  function start() {
    var q = qs();
    var models = Object.keys(M.models).filter(function (m) { return thInits(m).length; });
    if (!models.length) { $("thNote").textContent = "時間高度断面図がまだありません（次の更新で作られます）。"; return; }
    state.model = models.indexOf(q.model) >= 0 ? q.model : models[0];
    state.init = q.init || ""; state.point = q.point || "";
    fill($("thModel"), models.map(function (m) { return [m, M.models[m].label]; }), state.model);
    $("thModel").onchange = function () { state.model = this.value; state.init = ""; render(); };
    $("thInit").onchange = function () { state.init = this.value; render(); };
    $("thUpdated").textContent = "更新 " + (M.updated || "");
    var m = M.models[state.model];
    $("thCredit").textContent = (m && m.credit ? m.credit + "　" : "") + (M.disclaimer || "");
    render();
  }

  fetch(OUT + "manifest.json", { cache: "no-store" }).then(function (r) { return r.json(); })
    .then(function (j) { M = j; start(); })
    .catch(function () { $("thNote").textContent = "manifest.json を読めません。先に update_latest.py を実行してください。"; });
})();

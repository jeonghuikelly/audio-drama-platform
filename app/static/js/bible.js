// 인물표·장소표·줄거리/관계도 보기·수정 화면
// 전체 자료를 JSON으로 불러와 표로 편집하고, [저장] 시 통째로 서버에 보낸다.
// 사용자 입력은 value/textContent 로만 넣는다 (innerHTML 사용 안 함).
(function () {
  "use strict";
  var cfg = JSON.parse(document.getElementById("bible-config").textContent);
  var data = null;
  var dirty = false;
  var saveBtn = document.getElementById("save-btn");
  var statusEl = document.getElementById("status");

  // ------------------------------------------------------------ 변환 도우미
  function splitBlocks(text) {
    return (text || "").split(/\n\s*\n/).map(function (s) { return s.trim(); }).filter(Boolean);
  }
  function joinBlocks(list) { return (list || []).join("\n\n"); }
  function otherToText(list) {
    return (list || []).map(function (q) { return q.speaker ? q.speaker + ": " + q.text : q.text; }).join("\n\n");
  }
  function textToOther(text) {
    return splitBlocks(text).map(function (block) {
      var m = block.match(/^([^:\n]{1,20}):\s*([\s\S]+)$/);
      return m ? { speaker: m[1].trim(), text: m[2].trim() } : { speaker: "", text: block };
    });
  }
  function splitComma(text) { return (text || "").split(",").map(function (s) { return s.trim(); }).filter(Boolean); }

  // ------------------------------------------------------------ DOM
  function el(tag, attrs, children) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") e.textContent = attrs[k];
      else if (k === "className") e.className = attrs[k];
      else e.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) e.appendChild(c); });
    return e;
  }
  function autoHeight(t) { t.style.height = "auto"; t.style.height = (t.scrollHeight + 2) + "px"; }
  function field(value, onChange, multiline, cls) {
    var input = multiline ? el("textarea", { rows: "2", className: cls || "" }) : el("input", { className: cls || "" });
    input.value = value || "";
    input.addEventListener("input", function () { onChange(input.value); markDirty(); if (multiline) autoHeight(input); });
    return input;
  }
  function rowButtons(list, i, rerender) {
    var up = el("button", { type: "button", className: "btn btn-small", text: "↑", title: "위로" });
    up.addEventListener("click", function () {
      if (i === 0) return;
      var t = list[i - 1]; list[i - 1] = list[i]; list[i] = t; markDirty(); rerender();
    });
    var del = el("button", { type: "button", className: "btn btn-small btn-danger", text: "−", title: "삭제" });
    del.addEventListener("click", function () {
      if (!confirm("이 항목을 삭제할까요?")) return;
      list.splice(i, 1); markDirty(); rerender();
    });
    return el("td", { className: "c-act" }, [up, del]);
  }
  function td(child, cls) { return el("td", { className: cls || "" }, [child]); }

  // ------------------------------------------------------------ 렌더링
  function renderCharacters() {
    var body = document.getElementById("characters-body");
    body.textContent = "";
    data.characters.forEach(function (c, i) {
      var tr = el("tr");
      tr.appendChild(td(field(c.section, function (v) { c.section = v.trim(); }), "c-section"));
      tr.appendChild(td(field(c.group, function (v) { c.group = v; }), "c-group"));
      var name = field(c.name, function (v) { c.name = v; });
      var nameTd = td(name, "c-name");
      if (c.line_count) nameTd.appendChild(el("span", { className: "muted small", text: "대사 " + c.line_count }));
      tr.appendChild(nameTd);
      tr.appendChild(td(field(c.description, function (v) { c.description = v; }, true), "c-desc"));
      tr.appendChild(td(field(joinBlocks(c.narration_quotes), function (v) { c.narration_quotes = splitBlocks(v); }, true), "c-quote"));
      tr.appendChild(td(field(otherToText(c.other_quotes), function (v) { c.other_quotes = textToOther(v); }, true), "c-quote"));
      tr.appendChild(td(field(joinBlocks(c.appearance), function (v) { c.appearance = splitBlocks(v); }, true), "c-appear"));
      tr.appendChild(td(field(c.remarks, function (v) { c.remarks = v; }, true), "c-remark"));
      tr.appendChild(rowButtons(data.characters, i, renderCharacters));
      body.appendChild(tr);
    });
    body.querySelectorAll("textarea").forEach(autoHeight);
  }

  function renderPlaces() {
    var body = document.getElementById("places-body");
    body.textContent = "";
    data.places.forEach(function (p, i) {
      var tr = el("tr");
      tr.appendChild(td(field(p.section, function (v) { p.section = v.trim(); }), "c-section"));
      tr.appendChild(td(field(p.region, function (v) { p.region = v; }), "c-group"));
      tr.appendChild(td(field(p.area, function (v) { p.area = v; }), "c-group"));
      tr.appendChild(td(field(p.name, function (v) { p.name = v; }), "c-name"));
      tr.appendChild(td(field((p.aliases || []).join(", "), function (v) { p.aliases = splitComma(v); }), "c-group"));
      tr.appendChild(td(field(joinBlocks(p.description_quotes), function (v) { p.description_quotes = splitBlocks(v); }, true), "c-quote"));
      tr.appendChild(rowButtons(data.places, i, renderPlaces));
      body.appendChild(tr);
    });
    body.querySelectorAll("textarea").forEach(autoHeight);
  }

  function renderPlot() {
    var overall = document.getElementById("overall");
    overall.value = data.overall_plot || "";
    autoHeight(overall);
    var box = document.getElementById("episodes-box");
    box.textContent = "";
    data.episodes.forEach(function (e) {
      var t = field(e.summary, function (v) { e.summary = v; }, true, "wide-text");
      box.appendChild(el("div", { className: "episode-summary" }, [el("strong", { text: e.title }), t]));
      autoHeight(t);
    });
    renderRelations();
  }

  function renderRelations() {
    var body = document.getElementById("relations-body");
    body.textContent = "";
    data.relations.forEach(function (r, i) {
      var tr = el("tr");
      tr.appendChild(td(field(r.a, function (v) { r.a = v; }), "c-name"));
      tr.appendChild(td(field(r.b, function (v) { r.b = v; }), "c-name"));
      tr.appendChild(td(field(r.relation, function (v) { r.relation = v; }, true), "c-desc"));
      tr.appendChild(td(field((r.episodes || []).join(", "), function (v) { r.episodes = splitComma(v); }), "c-desc"));
      tr.appendChild(rowButtons(data.relations, i, renderRelations));
      body.appendChild(tr);
    });
    body.querySelectorAll("textarea").forEach(autoHeight);
  }

  function renderAll() {
    var note = document.getElementById("note");
    note.value = data.note || "";
    autoHeight(note);
    renderCharacters();
    renderPlaces();
    renderPlot();
  }

  // ------------------------------------------------------------ 편집/저장
  function markDirty() {
    dirty = true;
    document.getElementById("dirty-indicator").classList.remove("hidden");
    saveBtn.disabled = cfg.locked;
  }

  document.getElementById("note").addEventListener("input", function (e) { data.note = e.target.value; markDirty(); autoHeight(e.target); });
  document.getElementById("overall").addEventListener("input", function (e) { data.overall_plot = e.target.value; markDirty(); autoHeight(e.target); });
  document.getElementById("add-character").addEventListener("click", function () {
    data.characters.push({ name: "새 인물", group: "기타", description: "", narration_quotes: [], other_quotes: [],
                           appearance: [], remarks: "", section: "", line_count: 0 });
    markDirty(); renderCharacters();
  });
  document.getElementById("add-place").addEventListener("click", function () {
    data.places.push({ name: "새 장소", region: "기타", area: "", description_quotes: [], aliases: [], section: "" });
    markDirty(); renderPlaces();
  });
  document.getElementById("add-relation").addEventListener("click", function () {
    data.relations.push({ a: "", b: "", relation: "", episodes: [] });
    markDirty(); renderRelations();
  });

  function save() {
    if (!dirty || cfg.locked) return;
    saveBtn.disabled = true;
    statusEl.textContent = "저장 중…";
    fetch("/api/projects/" + cfg.projectId + "/bible?stage=" + encodeURIComponent(cfg.stage), {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    })
      .then(function (r) { return r.json().then(function (d) { if (!r.ok) throw new Error(d.error || "저장 실패"); return d; }); })
      .then(function () {
        dirty = false;
        document.getElementById("dirty-indicator").classList.add("hidden");
        statusEl.textContent = "저장했습니다.";
      })
      .catch(function (e) { saveBtn.disabled = false; statusEl.textContent = "저장하지 못했습니다: " + e.message; });
  }
  saveBtn.addEventListener("click", save);
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); save(); }
  });
  window.addEventListener("beforeunload", function (e) { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

  // ------------------------------------------------------------ 탭
  document.querySelectorAll(".tab").forEach(function (tab) {
    tab.addEventListener("click", function () {
      document.querySelectorAll(".tab").forEach(function (t) { t.classList.toggle("active", t === tab); });
      document.querySelectorAll(".tab-panel").forEach(function (p) {
        p.classList.toggle("hidden", p.id !== "tab-" + tab.dataset.tab);
      });
      document.querySelectorAll(".tab-panel:not(.hidden) textarea").forEach(autoHeight);
    });
  });

  fetch("/api/projects/" + cfg.projectId + "/bible?stage=" + encodeURIComponent(cfg.stage))
    .then(function (r) { return r.json(); })
    .then(function (d) { data = d; renderAll(); })
    .catch(function () { statusEl.textContent = "불러오지 못했습니다."; });
})();

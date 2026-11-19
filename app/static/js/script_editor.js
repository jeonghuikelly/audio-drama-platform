// 대본 검증·수정 화면
// - 화 단위로 불러와서 표로 편집하고, [저장] 시 그 화 전체를 서버에 보낸다.
// - 사용자 입력은 항상 value/textContent 로 넣는다 (innerHTML 사용 안 함 → 스크립트 삽입 방지)
(function () {
  "use strict";
  var cfg = JSON.parse(document.getElementById("editor-config").textContent);
  // 화 단위 조회/저장 주소 (작업본 번호 포함)
  function episodeUrl(index) {
    return "/api/projects/" + cfg.projectId + "/script/episodes/" + index + "?work=" + (cfg.work || 1);
  }
  var SPEAKER_TYPES = ["대사", "속마음"];
  var FIXED_CHAR = { "해설": "해설", "효과음": "E", "음악": "M", "메시지": "메시지", "상태창": "상태창" };

  var state = { index: null, lines: [], dirty: false };
  var body = document.getElementById("editor-body");
  var saveBtn = document.getElementById("save-btn");
  var dirtyEl = document.getElementById("dirty-indicator");
  var statusEl = document.getElementById("editor-status");
  var filterEl = document.getElementById("filter-review");

  // ---------------------------------------------------------------- 표시 규칙 (서버 ScriptLine 과 동일)
  function isSpeaker(l) { return SPEAKER_TYPES.indexOf(l.type) >= 0; }
  function needsYellow(l) { return l.speaker_uncertain || (isSpeaker(l) && !l.character); }
  function needsReview(l) { return needsYellow(l) || l.text_uncertain || l.scene_uncertain; }
  function rowClass(l) {
    if (l.type === "구분선" || l.type === "씬전환") return "row-divider";
    if (l.special === "회상") return "row-flashback";
    if (l.special === "상상") return "row-imagination";
    if (l.special === "전화") return "row-phone";
    if (l.special) return "row-special";
    if (l.type === "메시지") return "row-message";
    if (l.type === "상태창") return "row-status";
    if (l.type === "문서") return "row-special";
    return "";
  }
  function prefix(l) {
    if (l.type === "속마음") return "(속)";
    if (l.type === "효과음" || l.type === "음악") return "< >";
    return "";
  }

  // ---------------------------------------------------------------- DOM 도우미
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
  function select(options, value) {
    var s = el("select");
    options.forEach(function (o) {
      var opt = el("option", { value: o, text: o === "" ? "-" : o });
      if (o === value) opt.selected = true;
      s.appendChild(opt);
    });
    return s;
  }
  function autoHeight(t) { t.style.height = "auto"; t.style.height = (t.scrollHeight + 2) + "px"; }

  // ---------------------------------------------------------------- 렌더링
  function renderRow(i) {
    var l = state.lines[i];
    var tr = el("tr", { "data-i": i });
    var fixed = FIXED_CHAR[l.type];
    var noDialogue = l.type === "구분선" || l.type === "씬전환";

    var typeSel = select(cfg.lineTypes, l.type);
    typeSel.addEventListener("change", function () { update(i, { type: typeSel.value }); });

    var charInput = el("input", { list: "character-list", maxlength: "100" });
    charInput.value = fixed || l.character || "";
    if (fixed || noDialogue) charInput.disabled = true;
    // 배역을 직접 고치면 화자 확인이 끝난 것으로 본다
    charInput.addEventListener("change", function () {
      update(i, { character: charInput.value.trim().replace(/\?+$/, ""), speaker_uncertain: false });
    });

    var sceneInput = el("input", { maxlength: "200" });
    sceneInput.value = l.type === "씬전환" ? "씬 전환" : (l.scene || "");
    if (l.type === "씬전환") sceneInput.disabled = true;
    sceneInput.addEventListener("change", function () {
      update(i, { scene: sceneInput.value.trim(), scene_uncertain: sceneInput.value.trim() === "[?]" });
    });

    var text = el("textarea", { rows: "1" });
    text.value = l.type === "구분선" ? "***" : (l.text || "");
    if (noDialogue) text.disabled = true;
    text.addEventListener("change", function () { update(i, { text: text.value }); });
    text.addEventListener("input", function () { autoHeight(text); markDirty(); });

    var note = el("textarea", { rows: "1" });
    note.value = l.note || "";
    note.addEventListener("change", function () { update(i, { note: note.value }); });
    note.addEventListener("input", function () { autoHeight(note); markDirty(); });

    var specialSel = select(cfg.specials, l.special || "");
    specialSel.addEventListener("change", function () { update(i, { special: specialSel.value }); });

    var confirmBtn = el("button", { type: "button", className: "btn btn-small", text: "확인", title: "검토 완료 (노랑/빨강 표시 해제)" });
    confirmBtn.addEventListener("click", function () {
      if (isSpeaker(state.lines[i]) && !state.lines[i].character) {
        alert("배역을 입력한 뒤 확인해 주세요.");
        charInput.focus();
        return;
      }
      update(i, { speaker_uncertain: false, text_uncertain: false, scene_uncertain: false });
    });
    var addBtn = el("button", { type: "button", className: "btn btn-small", text: "+", title: "아래에 행 추가" });
    addBtn.addEventListener("click", function () { insertAfter(i); });
    var delBtn = el("button", { type: "button", className: "btn btn-small btn-danger", text: "−", title: "행 삭제" });
    delBtn.addEventListener("click", function () { removeRow(i); });

    var charTd = el("td", { className: "c-char" + (needsYellow(l) ? " cell-yellow" : "") }, [charInput]);
    if (l.speaker_uncertain && l.character) charTd.appendChild(el("span", { className: "q-mark", text: "?" }));
    var textTd = el("td", { className: "c-text" + (l.text_uncertain ? " cell-red" : "") });
    if (prefix(l)) textTd.appendChild(el("span", { className: "prefix", text: prefix(l) }));
    textTd.appendChild(text);

    tr.className = rowClass(l) + (needsReview(l) ? " needs-review" : "");
    [
      el("td", { className: "c-no", text: String(i + 1) }),
      el("td", { className: "c-type" }, [typeSel]),
      charTd,
      el("td", { className: "c-scene" + (l.scene_uncertain ? " cell-red" : "") }, [sceneInput]),
      textTd,
      el("td", { className: "c-note" + (needsYellow(l) ? " cell-yellow" : "") }, [note]),
      el("td", { className: "c-special" }, [specialSel]),
      el("td", { className: "c-act" }, [needsReview(l) ? confirmBtn : null, addBtn, delBtn]),
    ].forEach(function (td) { tr.appendChild(td); });
    return tr;
  }

  function render() {
    body.textContent = "";
    var frag = document.createDocumentFragment();
    state.lines.forEach(function (_, i) { frag.appendChild(renderRow(i)); });
    body.appendChild(frag);
    applyFilter();
    body.querySelectorAll("textarea").forEach(autoHeight);
    updateStatus();
  }

  function rerenderRow(i) {
    var old = body.querySelector('tr[data-i="' + i + '"]');
    var row = renderRow(i);
    if (old) body.replaceChild(row, old);
    row.querySelectorAll("textarea").forEach(autoHeight);
    applyFilter();
    updateStatus();
  }

  function applyFilter() {
    var only = filterEl.checked;
    body.querySelectorAll("tr").forEach(function (tr) {
      tr.style.display = only && !tr.classList.contains("needs-review") ? "none" : "";
    });
  }

  function updateStatus() {
    var review = state.lines.filter(needsReview).length;
    statusEl.textContent = state.index === null ? "" :
      state.lines.length + "행 · 이 화의 검토 필요 " + review + "행";
    var badge = document.querySelector('[data-review="' + state.index + '"]');
    if (badge && !state.dirty) { badge.textContent = review; badge.classList.toggle("zero", review === 0); }
  }

  // ---------------------------------------------------------------- 편집
  function markDirty() {
    state.dirty = true;
    dirtyEl.classList.remove("hidden");
    saveBtn.disabled = cfg.locked;
  }
  function update(i, changes) {
    Object.keys(changes).forEach(function (k) { state.lines[i][k] = changes[k]; });
    var l = state.lines[i];
    if (FIXED_CHAR[l.type] || l.type === "구분선" || l.type === "씬전환") { l.character = ""; l.speaker_uncertain = false; }
    markDirty();
    rerenderRow(i);
  }
  function blankLine() {
    return { type: "해설", text: "", character: "", scene: "", note: "", special: "", muffled: false,
             speaker_uncertain: false, text_uncertain: false, scene_uncertain: false, hints: [], speaker_confidence: null };
  }
  function insertAfter(i) {
    state.lines.splice(i + 1, 0, blankLine());
    markDirty();
    render();
  }
  function removeRow(i) {
    var l = state.lines[i];
    var preview = (l.type === "구분선" ? "***" : (l.text || "")).slice(0, 40);
    if (!confirm((i + 1) + "행을 삭제할까요?\n" + preview)) return;
    state.lines.splice(i, 1);
    markDirty();
    render();
  }

  // ---------------------------------------------------------------- 불러오기 / 저장
  function scrollToLine(line) {
    if (!line) return;
    if (filterEl.checked) { filterEl.checked = false; applyFilter(); }
    var row = body.querySelector('tr[data-i="' + (line - 1) + '"]');
    if (!row) return;
    row.scrollIntoView({ block: "center" });
    row.classList.add("flash");
    setTimeout(function () { row.classList.remove("flash"); }, 2000);
  }

  function load(index, line) {
    if (index === state.index && !state.dirty) { scrollToLine(line); return; }
    if (state.dirty && !confirm("저장하지 않은 변경이 있습니다. 버리고 다른 화로 이동할까요?")) return;
    statusEl.textContent = "불러오는 중…";
    fetch(episodeUrl(index))
      .then(function (r) { return r.json().then(function (d) { if (!r.ok) throw new Error(d.error || "불러오기 실패"); return d; }); })
      .then(function (data) {
        state.index = index;
        state.lines = data.lines;
        state.dirty = false;
        dirtyEl.classList.add("hidden");
        saveBtn.disabled = true;
        document.getElementById("episode-title").textContent = data.title;
        document.querySelectorAll(".ep-link").forEach(function (b) {
          b.classList.toggle("active", Number(b.dataset.index) === index);
        });
        render();
        scrollToLine(line);
        try { localStorage.setItem("ads-ep-" + cfg.projectId, String(index)); } catch (e) { /* 무시 */ }
      })
      .catch(function (e) { statusEl.textContent = e.message; });
  }

  function save() {
    if (state.index === null || cfg.locked) return;
    // 아직 change 이벤트가 안 난 입력칸 반영
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    saveBtn.disabled = true;
    statusEl.textContent = "저장 중…";
    var payload = state.lines.map(function (l) {
      return { type: l.type, text: l.text || "", character: l.character || "", scene: l.scene || "",
               note: l.note || "", special: l.special || "", muffled: !!l.muffled,
               speaker_uncertain: !!l.speaker_uncertain, text_uncertain: !!l.text_uncertain,
               scene_uncertain: !!l.scene_uncertain, hints: l.hints || [], speaker_confidence: l.speaker_confidence };
    });
    fetch(episodeUrl(state.index), {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lines: payload }),
    })
      .then(function (r) { return r.json().then(function (d) { if (!r.ok) throw new Error(d.error || "저장 실패"); return d; }); })
      .then(function (data) {
        state.lines = data.lines;
        state.dirty = false;
        dirtyEl.classList.add("hidden");
        render();
        document.getElementById("total-review").textContent = data.summary.review_needed;
        statusEl.textContent = "저장했습니다. · " + statusEl.textContent;
      })
      .catch(function (e) { saveBtn.disabled = false; statusEl.textContent = "저장하지 못했습니다: " + e.message; });
  }

  // ---------------------------------------------------------------- 이벤트
  document.querySelectorAll(".ep-link").forEach(function (b) {
    b.addEventListener("click", function () { load(Number(b.dataset.index)); });
  });
  document.querySelectorAll(".review-row").forEach(function (tr) {
    function go() { load(Number(tr.dataset.ep), Number(tr.dataset.line)); }
    tr.addEventListener("click", go);
    tr.addEventListener("keydown", function (e) { if (e.key === "Enter") go(); });
  });
  filterEl.addEventListener("change", applyFilter);
  saveBtn.addEventListener("click", save);
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); save(); }
  });
  window.addEventListener("beforeunload", function (e) {
    if (state.dirty) { e.preventDefault(); e.returnValue = ""; }
  });

  var first = 0;
  try { first = Number(localStorage.getItem("ads-ep-" + cfg.projectId) || 0); } catch (e) { first = 0; }
  if (!document.querySelector('.ep-link[data-index="' + first + '"]')) first = 0;
  if (document.querySelector(".ep-link")) load(first);
})();

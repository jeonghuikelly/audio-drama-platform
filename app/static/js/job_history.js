// 변환 기록: 체크한 변환을 작업본에 반영 / 기록 삭제 (전체 선택, 버튼 켜기, 확인 창)
// 실제 검사(결과가 있는지, 진행 중인지)는 서버에서 다시 한다.
(function () {
  var form = document.querySelector("[data-job-form]");
  if (!form) return;
  var applyBtn = form.querySelector('[data-job-action="apply"]');
  var deleteBtn = form.querySelector('[data-job-action="delete"]');
  var target = form.querySelector("[data-job-target]");
  var checkAll = form.querySelector("[data-check-all]");
  var boxes = Array.prototype.slice.call(form.querySelectorAll('input[name="seqs"]'))
    .filter(function (b) { return !b.disabled; }); // 진행 중인 변환은 고를 수 없음
  var lastAction = "apply";

  function checked() { return boxes.filter(function (b) { return b.checked; }); }
  function withResult(items) { return items.filter(function (b) { return b.dataset.hasResult === "1"; }); }
  function label(items) { return items.map(function (b) { return "#" + b.value; }).join(", "); }

  function refresh() {
    var items = checked();
    var usable = withResult(items);
    applyBtn.disabled = !usable.length || applyBtn.dataset.locked === "1";
    deleteBtn.disabled = !items.length;
    applyBtn.textContent = usable.length ? "반영 (" + usable.length + ")" : "반영";
    deleteBtn.textContent = items.length ? "기록 삭제 (" + items.length + ")" : "기록 삭제";
    if (checkAll) {
      checkAll.checked = items.length > 0 && items.length === boxes.length;
      checkAll.indeterminate = items.length > 0 && items.length < boxes.length;
    }
    boxes.forEach(function (b) { b.closest("tr").classList.toggle("is-selected", b.checked); });
  }

  if (checkAll) {
    checkAll.addEventListener("change", function () {
      boxes.forEach(function (b) { b.checked = checkAll.checked; });
      refresh();
    });
  }
  boxes.forEach(function (b) { b.addEventListener("change", refresh); });
  applyBtn.addEventListener("click", function () { lastAction = "apply"; });
  deleteBtn.addEventListener("click", function () { lastAction = "delete"; });

  form.addEventListener("submit", function (e) {
    var action = (e.submitter && e.submitter.dataset.jobAction) || lastAction;
    var items = checked();
    var message;
    if (action === "delete") {
      message = "변환 기록 " + label(items) + " 을(를) 삭제합니다.\n"
        + "저장된 AI 결과도 지워져 다시 반영할 수 없습니다. (작업본에 이미 들어간 내용과 캐시는 그대로)\n진행할까요?";
    } else {
      var usable = withResult(items);
      var skipped = items.filter(function (b) { return b.dataset.hasResult !== "1"; });
      var where = target.options[target.selectedIndex].text;
      message = "변환 " + label(usable) + " 결과를 '" + where + "' 반영합니다.\n"
        + "같은 화는 이 결과로 바뀌고, 바뀌기 전 상태는 버전으로 남습니다."
        + (skipped.length ? "\n(결과가 없는 " + label(skipped) + " 은(는) 건너뜁니다)" : "") + "\n진행할까요?";
    }
    if (!items.length || !confirm(message)) { e.preventDefault(); return; }
    // 두 번 누르기 방지 (제출이 시작된 뒤에 끈다)
    setTimeout(function () { applyBtn.disabled = true; deleteBtn.disabled = true; }, 0);
  });

  // 뒤로 가기로 돌아왔을 때 체크 상태에 맞춰 버튼을 다시 맞춘다
  window.addEventListener("pageshow", refresh);
  refresh();
})();

// 작품 목록: 체크한 작품 삭제 (전체 선택, 선택 개수 표시, 삭제 전 확인)
//           오디오드라마 작품 하나 재실행 (원고 분석부터 다시, 확정 버전이 있으면 한 번 더 동의)
// 실제 삭제·재실행과 검사(AI 작업 중인지 등)는 서버에서 다시 한다.
(function () {
  var form = document.querySelector("[data-delete-form]");
  if (!form) return;
  var button = form.querySelector("[data-delete-button]");
  var rerunButton = form.querySelector("[data-rerun-button]");
  var rerunConfirmed = form.querySelector("[data-rerun-confirmed]");
  var checkAll = form.querySelector("[data-check-all]");
  var boxes = Array.prototype.slice.call(form.querySelectorAll('input[name="project_ids"]'));
  var MAX_TITLES = 10; // 확인 창에 보여줄 작품명 수

  function checkedBoxes() {
    return boxes.filter(function (b) { return b.checked; });
  }

  function refresh() {
    var n = checkedBoxes().length;
    button.disabled = n === 0;
    button.textContent = n ? "선택 삭제 (" + n + ")" : "선택 삭제";
    var only = n === 1 ? checkedBoxes()[0] : null;
    rerunButton.disabled = !(only && only.dataset.drama === "1");
    rerunButton.title = only && only.dataset.drama === "1"
      ? "'" + only.dataset.title + "' 을(를) 원고 분석부터 다시 시작"
      : "오디오드라마 작품을 하나만 선택하면 누를 수 있습니다";
    checkAll.checked = n > 0 && n === boxes.length;
    checkAll.indeterminate = n > 0 && n < boxes.length;
    boxes.forEach(function (b) { b.closest("tr").classList.toggle("is-selected", b.checked); });
  }

  checkAll.addEventListener("change", function () {
    boxes.forEach(function (b) { b.checked = checkAll.checked; });
    refresh();
  });
  boxes.forEach(function (b) { b.addEventListener("change", refresh); });

  form.addEventListener("submit", function (e) {
    var items = checkedBoxes();
    if (!items.length) { e.preventDefault(); return; }
    rerunConfirmed.disabled = true;
    if (e.submitter === rerunButton) {
      var p = items[0];
      if (items.length !== 1 || p.dataset.drama !== "1") { e.preventDefault(); return; }
      var msg = "'" + p.dataset.title + "' 을(를) 원고 분석부터 다시 시작합니다.\n\n"
        + "원고는 그대로 두고, 작업본(버전 포함)·AI 변환 기록·인물표를 모두 삭제합니다.\n"
        + "삭제하면 되돌릴 수 없습니다. AI 대본 변환은 상세 화면에서 다시 시작해 주세요.\n\n진행할까요?";
      if (!confirm(msg)) { e.preventDefault(); return; }
      if (p.dataset.confirmed) {
        if (!confirm("차수 확정 버전(" + p.dataset.confirmed + ")이 삭제됩니다. 계속하시겠습니까?")) { e.preventDefault(); return; }
        rerunConfirmed.disabled = false;
        rerunConfirmed.value = "1";
      }
      rerunButton.disabled = true;
      button.disabled = true;
      rerunButton.textContent = "재실행 중…";
      return;
    }
    var titles = items.slice(0, MAX_TITLES).map(function (b) { return "• " + b.dataset.title; });
    if (items.length > MAX_TITLES) titles.push("… 외 " + (items.length - MAX_TITLES) + "개");
    var message = "다음 " + items.length + "개 작품과 관련 정보(원고·대본·AI 변환 기록·인물표·오디오북 파일)를 모두 삭제합니다.\n"
      + "삭제하면 되돌릴 수 없습니다.\n\n" + titles.join("\n") + "\n\n진행할까요?";
    if (!confirm(message)) { e.preventDefault(); return; }
    button.disabled = true; // 두 번 누르기 방지
    button.textContent = "삭제 중…";
  });

  // 뒤로 가기로 돌아왔을 때 체크 상태에 맞춰 버튼을 다시 맞춘다
  window.addEventListener("pageshow", refresh);
  refresh();
})();

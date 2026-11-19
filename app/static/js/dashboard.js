// 작품 목록: 체크한 작품 삭제 (전체 선택, 선택 개수 표시, 삭제 전 확인)
// 실제 삭제와 검사(AI 작업 중인지 등)는 서버에서 다시 한다.
(function () {
  var form = document.querySelector("[data-delete-form]");
  if (!form) return;
  var button = form.querySelector("[data-delete-button]");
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

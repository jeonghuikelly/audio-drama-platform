// 작품 상세의 차수 상자: [확정 차수 삭제] — 라디오로 고른 차수의 확정을 삭제하기 전 확인
// 가장 나중 차수만 지울 수 있다 (검사는 서버에서 다시 한다: stage_service.unconfirm)
(function () {
  var button = document.querySelector("[data-unconfirm]");
  if (!button) return;
  button.addEventListener("click", function (e) {
    var picked = button.form.querySelector('input[name="stage"]:checked');
    if (!picked) { e.preventDefault(); return; }
    var name = picked.dataset.label;
    if (picked.dataset.confirmed !== "1") {
      e.preventDefault();
      alert(name + "는 아직 확정하지 않은 차수입니다. 가장 나중 확정 차수(" + button.dataset.current + ")를 골라 주세요.");
      return;
    }
    var msg = name + " 확정을 삭제합니다.\n\n"
      + "- " + name + " 확정 버전을 백업 없이 삭제합니다. 확정하지 않은 상태로 돌아갑니다.\n"
      + "- 작업본 지금 내용은 그대로입니다.\n"
      + (button.dataset.bible ? "- " + name + " 인물표(" + button.dataset.bible + ")도 삭제됩니다.\n" : "")
      + "\n되돌릴 수 없습니다. 진행할까요?";
    if (!confirm(msg)) e.preventDefault();
  });
})();

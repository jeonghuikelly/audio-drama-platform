// 업로드 폼: 선택한 파일명 표시 + 확장자/용량 사전 확인
// (최종 검증은 서버에서 다시 수행한다)
document.querySelectorAll("[data-upload-form]").forEach(function (form) {
  var input = form.querySelector("[data-file-input]");
  var nameEl = form.querySelector("[data-file-name]");
  var errorEl = form.querySelector("[data-file-error]");
  var maxMb = Number(form.dataset.maxMb || 20);

  function validate() {
    var file = input.files && input.files[0];
    errorEl.classList.add("hidden");
    errorEl.textContent = "";
    if (!file) {
      nameEl.textContent = "선택된 파일 없음";
      return true;
    }
    var sizeMb = file.size / 1024 / 1024;
    nameEl.textContent = "선택된 파일: " + file.name + " (" + sizeMb.toFixed(2) + " MB)";

    var message = "";
    if (!file.name.toLowerCase().endsWith(".docx")) {
      message = "DOCX 파일(.docx)만 업로드할 수 있습니다.";
    } else if (file.size > maxMb * 1024 * 1024) {
      message = "파일 크기는 " + maxMb + "MB 이하여야 합니다.";
    } else if (file.size === 0) {
      message = "빈 파일은 업로드할 수 없습니다.";
    }
    if (message) {
      errorEl.textContent = message;
      errorEl.classList.remove("hidden");
      return false;
    }
    return true;
  }

  input.addEventListener("change", validate);
  form.addEventListener("submit", function (e) {
    if (!validate()) e.preventDefault();
  });
});

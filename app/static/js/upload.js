// 업로드 폼: 선택한 파일명 표시 + 확장자/용량 사전 확인 (최종 검증은 서버에서 다시 수행한다)
// 파일 칸([data-file-field])마다 허용 확장자(data-ext)와 최대 용량(data-max-mb)이 따로 있다.
// 신규 작품 등록 화면은 PDF·DOCX 칸이 둘 다 있으므로, 둘 다 고르면 하나만 고르라고 알린다.
document.querySelectorAll("[data-upload-form]").forEach(function (form) {
  var fields = Array.prototype.slice.call(form.querySelectorAll("[data-file-field]"));
  var bothError = form.querySelector("[data-both-error]");
  var KIND = { ".pdf": "PDF 파일(.pdf)", ".docx": "DOCX 파일(.docx)" };

  function validateField(field) {
    var input = field.querySelector("[data-file-input]");
    var nameEl = field.querySelector("[data-file-name]");
    var errorEl = field.querySelector("[data-file-error]");
    var ext = field.dataset.ext || ".docx";
    var maxMb = Number(field.dataset.maxMb || 20);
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
    if (!file.name.toLowerCase().endsWith(ext)) {
      message = (KIND[ext] || ext) + "만 업로드할 수 있습니다.";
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

  function chosenCount() {
    return fields.filter(function (f) {
      var input = f.querySelector("[data-file-input]");
      return input.files && input.files.length;
    }).length;
  }

  function validate() {
    var ok = fields.map(validateField).every(Boolean);
    if (bothError) {
      var both = chosenCount() > 1;
      bothError.classList.toggle("hidden", !both);
      ok = ok && !both;
    }
    return ok;
  }

  fields.forEach(function (f) {
    f.querySelector("[data-file-input]").addEventListener("change", validate);
  });
  form.addEventListener("submit", function (e) {
    if (!validate()) { e.preventDefault(); return; }
    // PDF 변환은 시간이 걸릴 수 있으므로 버튼에 진행 중 표시 (두 번 누르기 방지)
    var pdf = form.querySelector('[data-file-field][data-ext=".pdf"] [data-file-input]');
    var button = form.querySelector('button[type="submit"]');
    if (pdf && pdf.files && pdf.files.length && button) {
      setTimeout(function () { button.disabled = true; button.textContent = "PDF를 Word로 변환하는 중…"; }, 0);
    }
  });
});

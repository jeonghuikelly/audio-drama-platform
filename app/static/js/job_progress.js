// AI 작업 진행 상태 (대본 변환 · 인물표 생성): 2초마다 서버에서 진행률·남은 예상 시간을 받아오고,
// 그 사이에는 1초마다 시간을 줄여 보여준다. 작업이 끝나면(완료·중단·실패) 화면을 한 번 새로고침해 결과를 보여준다.
// 진행 상자([data-job-progress])가 여러 개면 각각 따로 갱신한다.
Array.prototype.forEach.call(document.querySelectorAll("[data-job-progress]"), function (box) {
  var url = box.dataset.url;
  var bar = box.querySelector("[data-p-bar]");
  var pct = box.querySelector("[data-p-percent]");
  var time = box.querySelector("[data-p-time]");
  var label = box.querySelector("[data-p-label]");
  var basis = box.querySelector("[data-p-basis]");
  var state = {
    elapsed: parseInt(box.dataset.elapsed || "0", 10),
    remaining: box.dataset.remaining === "" ? null : parseInt(box.dataset.remaining, 10),
    over: false
  };
  var failures = 0;

  function fmt(sec) {
    sec = Math.max(0, Math.round(sec));
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h) return h + "시간 " + m + "분";
    if (m) return s ? m + "분 " + s + "초" : m + "분";
    return s + "초";
  }

  function renderTime() {
    var text = "경과 " + fmt(state.elapsed);
    if (state.remaining !== null) {
      text += " · 남은 예상 " + (state.over || state.remaining <= 0
        ? "곧 끝남 (예상보다 오래 걸리는 중)" : "약 " + fmt(state.remaining));
    }
    time.textContent = text;
  }

  function apply(d) {
    if (!d.active) { location.reload(); return; }
    state.elapsed = d.elapsed;
    state.remaining = d.remaining;
    state.over = d.over;
    bar.style.width = d.percent + "%";
    pct.textContent = Math.round(d.percent) + "%";
    label.textContent = d.label_text || "";
    basis.textContent = d.basis ? "· " + d.basis : "";
    renderTime();
  }

  function poll() {
    fetch(url, { cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) { failures = 0; apply(d); })
      .catch(function () {
        // 서버가 다시 시작되는 중 등: 몇 번 실패하면 페이지를 새로고침 (5초 간격 새로고침과 같은 효과)
        failures += 1;
        if (failures >= 5) location.reload();
      });
  }

  setInterval(function () {
    state.elapsed += 1;
    if (state.remaining !== null && state.remaining > 0) state.remaining -= 1;
    renderTime();
  }, 1000);
  setInterval(poll, 2000);
  renderTime();
});

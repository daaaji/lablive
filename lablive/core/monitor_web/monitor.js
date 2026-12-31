"use strict";
const el = id => document.getElementById(id);
const labels = {running: "실행 중", completed: "완료", failed: "실패", aborted: "중단"};
const names = {temp_c: "온도 (°C)", setpoint_c: "목표 (°C)", meas_V: "전압 (V)", meas_I_A: "전류 (A)",
  bias_V: "바이어스 (V)", freq_Hz: "주파수 (Hz)", trip: "컴플라이언스", overload: "과부하",
  temp_deviation: "온도 이탈", out_on: "표본 기록 시 출력", Y: "어드미턴스 (S)",
  power_W: "광 출력 (W)", lambda_nm: "파장 (nm)", wavelength_nm: "파장 (nm)",
  I_pd_A: "광전류 (A)", G: "컨덕턴스 (S)", B: "서셉턴스 (S)", elapsed_s: "경과 시간 (s)"};
let token = "", selected = null, timer, pending;

function append(parent, tag, text) {
  const child = document.createElement(tag);
  child.textContent = text;
  parent.append(child);
  return child;
}

function render(runs) {
  const list = el("runs"), detail = el("detail");
  const active = runs.find(r => r.id === selected) || runs[0];
  list.replaceChildren();
  detail.replaceChildren();
  if (!active) {
    append(detail, "p", "저장된 회차가 없습니다.");
    return;
  }
  for (const run of runs) {
    const button = append(list, "button", run.recipe);
    button.setAttribute("aria-pressed", String(run === active));
    append(button, "span", labels[run.status] || run.status).className = run.status;
    const started = typeof run.started_at === "string" ? run.started_at : "";
    append(button, "small", started.replace("T", " "));
    button.onclick = () => { selected = run.id; render(runs); };
  }
  const info = append(detail, "dl", "");
  const shutdown = {confirmed: "종료 확인", unconfirmed: "종료 미확인"};
  for (const [label, value] of [["회차 ID", active.id], ["상태", labels[active.status] || active.status],
      ["시작", active.started_at], ["마지막 저장", active.saved_at], ["종료", active.ended_at],
      ["장비 종료", shutdown[active.shutdown]], ["표본 출처", active.stream], ["표본 순번", active.sample]]) {
    if (value == null) continue;
    append(info, "dt", label);
    append(info, "dd", String(value));
  }
  const values = Object.entries(active.values);
  if (!values.length) append(detail, "p", "표시할 수 있는 최신 수치가 없습니다.");
  const group = append(detail, "div", "");
  group.className = "metrics";
  for (const [key, value] of values) {
    const item = append(group, "div", names[key] || key);
    append(item, "b", Number(value.toPrecision(7)).toString());
  }
}

function disconnect(message) {
  clearTimeout(timer);
  if (pending) pending.abort();
  pending = null;
  token = "";
  selected = null;
  el("runs").replaceChildren();
  el("detail").replaceChildren();
  el("dashboard").hidden = true;
  el("login").hidden = false;
  el("notice").textContent = message;
  el("access").querySelector("button").disabled = false;
}

async function refresh() {
  const request = new AbortController();
  pending = request;
  const timeout = setTimeout(() => request.abort(), 5000);
  try {
    const response = await fetch("/api/status", {headers: {Authorization: "Bearer " + token},
      cache: "no-store", redirect: "error", signal: request.signal});
    if (pending !== request) return;
    if (response.status === 401) return disconnect("접속 토큰을 확인하세요.");
    if (!response.ok) throw Error();
    const data = await response.json();
    if (pending !== request) return;
    render(data.runs);
    el("login").hidden = true;
    el("dashboard").hidden = false;
    el("connection").className = "";
    el("connection").textContent = "조회 성공 · " + new Date(data.observed_at).toLocaleTimeString("ko-KR");
  } catch {
    if (pending !== request) return;
    if (el("dashboard").hidden) return disconnect("서버에 연결할 수 없습니다.");
    el("connection").className = "error";
    el("connection").textContent = "연결 끊김 · 이전 조회 결과 표시 중";
  } finally {
    clearTimeout(timeout);
  }
  if (pending === request) timer = setTimeout(refresh, 2000);
}

el("access").onsubmit = event => {
  event.preventDefault();
  token = el("token").value.trim();
  el("token").value = "";
  el("access").querySelector("button").disabled = true;
  refresh();
};
el("exit").onclick = () => disconnect("");
window.addEventListener("pagehide", () => disconnect(""));

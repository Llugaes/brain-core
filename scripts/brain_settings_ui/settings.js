"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("settings-form");
const fields = byId("settings-fields");
const remoteFields = byId("remote-fields");
const address = byId("base-url");
const model = byId("model");
const key = byId("api-key");
const reuse = byId("reuse-key");
const benchmark = byId("benchmark");
const testButton = byId("test");
const saveButton = byId("save");
const restoreButton = byId("restore");
const comparisonButton = byId("show-comparison");
const comparisonResults = byId("comparison-results");
const restoreDialog = byId("restore-dialog");
const customDefault = "text-embedding-3-large";
const methodLabels = {off: "基础检索", local: "本地模型", remote: "API 向量"};
const openaiURL = "https://api.openai.com/v1";
let compatibleURL = "";
const modelDrafts = {openai: customDefault, compatible: "", custom: customDefault};

let current = null;
let previousSource = "off";
let busy = false;
let tested = false;
let toastTimer;
let comparisonRequest = 0;

function selected() {
  return form.querySelector('input[name="source"]:checked');
}

function isRemote() {
  return Object.hasOwn(modelDrafts, selected().value);
}

function atSavedAddress() {
  return current?.has_key && current.base_url === address.value.trim().replace(/\/+$/, "");
}

function syncControls() {
  const source = selected().value;
  const remote = isRemote();
  fields.disabled = busy || !current;
  testButton.disabled = source === "off";
  saveButton.disabled = source === "off" || !tested;
  restoreButton.disabled = current?.mode !== "local" && current?.mode !== "remote";
  comparisonButton.disabled = !current;
  remoteFields.hidden = !remote;
  for (const input of remoteFields.querySelectorAll("input")) {
    input.disabled = !remote;
  }
  address.closest("label").hidden = source === "openai";
  const canReuse = atSavedAddress() && !key.value;
  byId("reuse-row").hidden = !canReuse;
  key.required = source === "openai" && !(canReuse && reuse.checked);
  reuse.disabled = !remote || !canReuse;
  const localNote = byId("local-note");
  localNote.hidden = source !== "local";
  localNote.textContent = current?.local_ready
    ? "模型已就绪，测试在本机完成。"
    : "点击测试即可安装模型。首次下载可能需要几分钟，安装后会自动测试。";
  testButton.textContent = source === "local" && !current?.local_ready ? "安装并测试" : "测试";
}

function feedback(message, error = false) {
  const element = byId("feedback");
  element.classList.toggle("error", error);
  element.textContent = message;
}

function toast(message, error = false) {
  const element = byId("toast");
  clearTimeout(toastTimer);
  element.classList.toggle("error", error);
  element.textContent = message;
  element.hidden = false;
  toastTimer = setTimeout(() => { element.hidden = true; }, 4300);
}

async function request(path, body) {
  const options = {cache: "no-store", credentials: "same-origin"};
  if (body !== undefined) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json"};
    if (current?.csrf) options.headers["X-CSRF-Token"] = current.csrf;
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("disconnected");
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || "unavailable");
  }
  return response.json();
}

function showError(error, fallback) {
  const messages = {
    disconnected: "本机设置服务已断开。请重新运行设置命令。",
    expired: "设置会话已过期。请重新运行设置命令。",
    unauthorized: "此链接已使用或授权无效。请重新运行设置命令。",
    forbidden: "当前页面未获授权。请从终端提供的链接打开设置。",
    invalid: "请核对 API 地址、模型名和密钥选项。修改后重新测试。",
    test_required: "请先测试当前设置，再保存并启用。",
  };
  if (["disconnected", "expired", "unauthorized", "forbidden"].includes(error.message)) {
    current = null;
    key.value = "";
    byId("current-mode").textContent = "会话不可用";
    byId("current-detail").hidden = true;
  }
  const message = messages[error.message] || fallback;
  feedback(message, true);
  toast(message, true);
  syncControls();
}

async function readStatus(fill = false) {
  current = await request("/api/status");
  byId("current-mode").textContent = `当前 · ${methodLabels[current.mode]}`;
  const detail = byId("current-detail");
  detail.textContent = current.mode === "remote"
    ? [current.model, current.base_url, current.benchmark ? "历史对照已授权" : "历史对照关闭"].filter(Boolean).join(" · ")
    : "";
  detail.hidden = !detail.textContent;
  if (fill) {
    const source = current.mode === "remote"
      ? current.base_url === openaiURL ? "openai"
        : (current.model === customDefault ? "custom" : "compatible")
      : current.mode;
    form.querySelector(`input[value="${source}"]`).checked = true;
    previousSource = source;
    address.value = current.base_url;
    model.value = current.mode === "remote" ? current.model : "";
    benchmark.checked = current.benchmark;
    reuse.checked = Boolean(atSavedAddress());
  }
  syncControls();
}

function resetTest() {
  tested = false;
  syncControls();
  feedback(selected().value === "off"
    ? "基础检索无需测试。当前使用其他方式时，可点恢复基础检索。"
    : "测试当前选项后即可保存并启用。");
}

function payload() {
  if (!isRemote()) return {mode: "local"};
  return {
    mode: "remote",
    base_url: address.value,
    model: model.value,
    key: key.value,
    benchmark: benchmark.checked,
    reuse_key: Boolean(atSavedAddress() && !key.value && reuse.checked),
  };
}

function resume(focus) {
  busy = false;
  syncControls();
  if (current && document.activeElement === document.body) {
    (focus.disabled ? selected() : focus).focus({preventScroll: true});
  }
}

form.addEventListener("change", (event) => {
  if (event.target.name === "source") {
    if (previousSource in modelDrafts) modelDrafts[previousSource] = model.value;
    if (previousSource === "compatible" || previousSource === "custom") {
      compatibleURL = address.value;
    }
    previousSource = selected().value;
    address.value = previousSource === "openai" ? openaiURL : compatibleURL;
    benchmark.checked = false;
    if (previousSource in modelDrafts) model.value = modelDrafts[previousSource];
    key.value = "";
    reuse.checked = Boolean(atSavedAddress());
  }
  resetTest();
});

form.addEventListener("input", (event) => {
  if (event.target === address) {
    key.value = "";
    reuse.checked = false;
    benchmark.checked = false;
  }
  if (event.target === key && key.value) reuse.checked = false;
  resetTest();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy || testButton.disabled) return;
  const data = payload();
  tested = false;
  busy = true;
  syncControls();
  feedback(data.mode === "local" && !current.local_ready ? "正在安装模型并测试…" : "正在使用公开样例测试…");
  try {
    const result = await request("/api/test", data);
    if (data.mode === "local") current.local_ready = true;
    tested = true;
    const latency = result.ms === null ? "" : ` · ${formatNumber(result.ms)} ms`;
    feedback(`测试通过 · ${result.dimensions} 维${latency}`);
    toast("测试通过，可以保存");
  } catch (error) {
    showError(error, "测试失败。请检查服务地址、模型、密钥或网络后重试。");
  } finally {
    resume(testButton);
  }
});

saveButton.addEventListener("click", async () => {
  if (busy || !tested) return;
  const data = payload();
  busy = true;
  tested = false;
  syncControls();
  feedback("正在保存…");
  let saved = false;
  try {
    await request("/api/save", data);
    saved = true;
    key.value = "";
    await readStatus();
    if (current.mode !== data.mode) throw new Error("unavailable");
    if (current.mode === "remote") {
      address.value = current.base_url;
      model.value = current.model;
      benchmark.checked = current.benchmark;
      reuse.checked = Boolean(atSavedAddress());
    }
    feedback("已保存并启用。");
    toast("设置已启用");
  } catch (error) {
    showError(error, saved ? "设置已保存，暂时无法读取生效状态。请刷新页面核对。" : "保存失败。请重新测试后再保存。");
  } finally {
    resume(saveButton);
  }
});

restoreButton.addEventListener("click", () => restoreDialog.showModal());
byId("restore-cancel").addEventListener("click", () => restoreDialog.close());
byId("restore-confirm").addEventListener("click", async () => {
  restoreDialog.close();
  if (busy) return;
  busy = true;
  tested = false;
  syncControls();
  feedback("正在恢复基础检索…");
  let saved = false;
  try {
    await request("/api/restore", {});
    saved = true;
    key.value = "";
    await readStatus(true);
    if (current.mode !== "off") throw new Error("unavailable");
    feedback("已恢复基础检索。");
    toast("基础检索已启用");
  } catch (error) {
    showError(error, saved ? "恢复已保存，暂时无法读取生效状态。请刷新页面核对。" : "恢复失败。请稍后重试。");
  } finally {
    resume(restoreButton);
  }
});

const number = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2});
const money = new Intl.NumberFormat("zh-CN", {style: "currency", currency: "USD", maximumFractionDigits: 8});

function formatNumber(value) {
  return value === null ? "—" : number.format(value);
}

comparisonButton.addEventListener("click", async () => {
  const attempt = ++comparisonRequest;
  const open = comparisonResults.hidden;
  comparisonResults.hidden = !open;
  comparisonButton.setAttribute("aria-expanded", String(open));
  comparisonButton.textContent = open ? "收起结果" : "查看结果";
  if (!open) return;

  const status = byId("comparison-status");
  const table = byId("comparison-table");
  const rows = byId("comparison-rows");
  status.hidden = false;
  status.textContent = "正在读取对照结果…";
  table.hidden = true;
  try {
    const data = await request("/api/comparison");
    if (attempt !== comparisonRequest) return;
    rows.replaceChildren();
    for (const row of data.rows) {
      const tr = rows.insertRow();
      const values = [
        row.label,
        `${formatNumber(row.hits)} / ${formatNumber(row.positives)}`,
        `${formatNumber(row.false_hits)} / ${formatNumber(row.negatives)}`,
        row.ms === null ? "—" : `${formatNumber(row.ms)} ms`,
        row.usd === null ? "—" : money.format(row.usd),
      ];
      for (const value of values) tr.insertCell().textContent = value;
    }
    status.hidden = data.rows.length > 0;
    status.textContent = "暂无对照结果。";
    table.hidden = data.rows.length === 0;
  } catch (error) {
    if (attempt !== comparisonRequest) return;
    status.textContent = "暂时无法读取对照结果。";
    if (["disconnected", "expired", "unauthorized", "forbidden"].includes(error.message)) {
      showError(error, status.textContent);
    }
  }
});

async function start() {
  const grant = location.hash.slice(1);
  if (grant) history.replaceState(null, "", location.pathname);
  try {
    if (grant) await request("/api/session", {grant});
    await readStatus(true);
    if (current.mode === "off") {
      feedback("基础检索已启用。选择其他方式即可测试。");
    } else {
      feedback("当前设置已启用。更改后可测试并保存。");
    }
  } catch (error) {
    byId("current-mode").textContent = "读取失败";
    showError(error, "无法读取本机设置。请重试。");
  }
}

start();

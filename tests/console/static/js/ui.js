/**
 * Right panel: agent load, resizable action list, queue.
 */
import { showToast, formatDetail } from "./toast.js";

export function setupUI({ queue, onAgentLoaded }) {
  const actionsList = document.getElementById("actions-list");
  const actionsToggle = document.getElementById("actions-toggle");
  const actionsBody = document.getElementById("actions-body");
  const actionsResize = document.getElementById("actions-resize");
  const queueList = document.getElementById("queue-list");
  const queueEmpty = document.getElementById("queue-empty");
  const queueClear = document.getElementById("queue-clear");
  const robotMeta = document.getElementById("robot-meta");
  const healthDot = document.getElementById("health-dot");
  const healthText = document.getElementById("health-text");
  const agentSelect = document.getElementById("agent-select");
  const agentLoadBtn = document.getElementById("agent-load-btn");
  const actionStatus = document.getElementById("action-status");
  const hintBar = document.getElementById("hint-bar");
  const stanceToggle = document.getElementById("stance-toggle");
  const stanceBody = document.getElementById("stance-body");
  const stanceHint = document.getElementById("stance-hint");
  const stanceFields = document.getElementById("stance-fields");
  const stanceApply = document.getElementById("stance-apply");
  const stanceReset = document.getElementById("stance-reset");
  const servoToggle = document.getElementById("servo-toggle");
  const servoBody = document.getElementById("servo-body");
  const servoHint = document.getElementById("servo-hint");
  const servoFields = document.getElementById("servo-fields");
  const servoReload = document.getElementById("servo-reload");
  const servoApply = document.getElementById("servo-apply");
  const servoSave = document.getElementById("servo-save");
  const servoResetMid = document.getElementById("servo-reset-mid");
  const servoGoHome = document.getElementById("servo-go-home");
  const servoStand = document.getElementById("servo-stand");

  /** @type {object[]} */
  let actions = [];
  /** @type {object} */
  let robot = { mode: "?", robot_host: "" };
  /** @type {Record<string, HTMLInputElement>} */
  const stanceInputs = {};
  /** @type {{id:number,label:string,leg:string}[]} */
  let servoLegend = [];
  /** @type {Record<string, HTMLInputElement>} */
  const servoNumInputs = {};
  /** @type {Record<string, HTMLInputElement>} */
  const servoRangeInputs = {};
  const STANCE_FIELDS = [
    { key: "roll_deg", label: "roll°", step: "0.5", min: "-31", max: "31", title: "正=右倾，负=左倾" },
    { key: "pitch_deg", label: "pitch°", step: "0.5", min: "-31", max: "31", title: "正=抬头，负=低头" },
    { key: "height", label: "height", step: "0.5", min: "-15", max: "-5", title: "越小站越高；-10 默认，-7 更稳" },
    { key: "x_shift", label: "x_shift", step: "0.1", min: "-10", max: "10", title: "越小越前倾，越大越后仰" },
    { key: "stance_x", label: "stance_x", step: "0.5", min: "-5", max: "5", title: "前后腿开合" },
    { key: "run_time", label: "run_ms", step: "50", min: "0", max: "3000", title: "姿态过渡时间 ms" },
  ];
  const STANCE_DEFAULTS = {
    roll_deg: 0,
    pitch_deg: 0,
    yaw: 0,
    height: -10,
    x_shift: -0.6,
    stance_x: 0,
    stance_y: 0,
    run_time: 500,
  };

  const HEIGHT_KEY = "console.actionsListHeight";
  const MIN_H = 120;
  const MAX_H = Math.max(200, window.innerHeight - 220);

  const savedH = Number(localStorage.getItem(HEIGHT_KEY));
  const initH = Number.isFinite(savedH) && savedH >= MIN_H ? savedH : 280;
  actionsList.style.height = `${Math.min(initH, MAX_H)}px`;
  actionsList.style.maxHeight = "none";

  function setStatus(msg, kind) {
    if (!actionStatus) return;
    actionStatus.textContent = msg || "";
    actionStatus.classList.remove("ok", "err");
    if (kind) actionStatus.classList.add(kind);
  }

  function actionParams(action) {
    return Array.isArray(action?.params) ? action.params : [];
  }

  function formatParamsSummary(params) {
    if (!params || typeof params !== "object") return "";
    const parts = [];
    const order = ["x", "y", "yaw_rate_deg", "angle_deg", "cost_time_sec"];
    const seen = new Set();
    for (const key of order) {
      if (params[key] == null || params[key] === "") continue;
      seen.add(key);
      if (key === "angle_deg") parts.push(`${params[key]}°`);
      else if (key === "yaw_rate_deg") parts.push(`ω${params[key]}`);
      else if (key === "cost_time_sec") parts.push(`t${params[key]}`);
      else parts.push(`${key}=${params[key]}`);
    }
    for (const [key, val] of Object.entries(params)) {
      if (seen.has(key) || val == null || val === "") continue;
      parts.push(`${key}=${val}`);
    }
    return parts.join(" ");
  }

  function collectParams(paramSpecs, inputsByName) {
    const params = {};
    for (const p of paramSpecs) {
      const name = p.name;
      if (!name) continue;
      const input = inputsByName.get(name);
      const fallback = p.default;
      const raw = input ? Number(input.value) : Number(fallback);
      params[name] = Number.isFinite(raw)
        ? raw
        : Number.isFinite(Number(fallback))
          ? Number(fallback)
          : 0;
    }
    return params;
  }

  function renderStanceFields(stance) {
    if (!stanceFields) return;
    stanceFields.innerHTML = "";
    for (const f of STANCE_FIELDS) {
      const lab = document.createElement("label");
      lab.className = "stance-field";
      const span = document.createElement("span");
      span.textContent = f.label;
      const input = document.createElement("input");
      input.type = "number";
      input.step = f.step;
      if (f.min != null) input.min = f.min;
      if (f.max != null) input.max = f.max;
      input.title = f.title;
      const val = stance?.[f.key];
      input.value =
        val != null && Number.isFinite(Number(val))
          ? String(val)
          : String(STANCE_DEFAULTS[f.key]);
      lab.append(span, input);
      stanceFields.appendChild(lab);
      stanceInputs[f.key] = input;
    }
  }

  function readStanceForm() {
    const out = {};
    for (const f of STANCE_FIELDS) {
      const input = stanceInputs[f.key];
      const raw = input ? Number(input.value) : Number(STANCE_DEFAULTS[f.key]);
      out[f.key] = Number.isFinite(raw) ? raw : STANCE_DEFAULTS[f.key];
    }
    out.yaw = 0;
    out.stance_y = 0;
    return out;
  }

  async function loadStance() {
    if (!stanceHint) return;
    try {
      const res = await fetch("/api/stance");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        stanceHint.textContent = data.detail || "无法读取站姿";
        renderStanceFields(STANCE_DEFAULTS);
        return;
      }
      stanceHint.textContent =
        data.hint ||
        (data.supported ? "可在线调整站姿" : "当前 Agent 不支持站姿标定");
      renderStanceFields(data.stance || STANCE_DEFAULTS);
      if (stanceApply) stanceApply.disabled = data.supported === false;
      if (stanceReset) stanceReset.disabled = data.supported === false;
    } catch (err) {
      stanceHint.textContent = String(err.message || err);
      renderStanceFields(STANCE_DEFAULTS);
    }
  }

  async function applyStance(updates) {
    const res = await fetch("/api/stance", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updates),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = formatDetail(data.detail || res.statusText);
      throw Object.assign(new Error(detail), { title: "站姿应用失败" });
    }
    if (data.stance) renderStanceFields(data.stance);
    if (data.hint && stanceHint) stanceHint.textContent = data.hint;
    return data;
  }

  function syncServoRowLimit(id) {
    const num = servoNumInputs[String(id)];
    const row = num?.closest(".servo-row");
    if (!row || !num) return;
    const v = Number(num.value);
    row.classList.toggle("at-limit", Math.abs(v) >= 100);
  }

  function renderServoFields(legend, deviations) {
    if (!servoFields) return;
    servoFields.innerHTML = "";
    servoLegend = legend || [];
    for (const key of Object.keys(servoNumInputs)) delete servoNumInputs[key];
    for (const key of Object.keys(servoRangeInputs)) delete servoRangeInputs[key];

    for (const item of servoLegend) {
      const id = String(item.id);
      const row = document.createElement("div");
      row.className = "servo-row";

      const name = document.createElement("span");
      name.className = "servo-name";
      name.textContent = item.label || `ID${id}`;
      name.title = `舵机 ID${id}`;

      const range = document.createElement("input");
      range.type = "range";
      range.min = "-100";
      range.max = "100";
      range.step = "1";

      const num = document.createElement("input");
      num.type = "number";
      num.min = "-100";
      num.max = "100";
      num.step = "1";

      const raw = deviations?.[id];
      const val = Number.isFinite(Number(raw)) ? Number(raw) : 0;
      range.value = String(val);
      num.value = String(val);

      const nudge = document.createElement("button");
      nudge.type = "button";
      nudge.className = "btn-nudge";
      nudge.textContent = "点动";
      nudge.title = "临时脉宽微调观察该腿（不改偏差）";

      const sync = (from) => {
        const v = Math.max(-100, Math.min(100, Number(from.value) || 0));
        range.value = String(v);
        num.value = String(v);
        syncServoRowLimit(id);
      };
      range.addEventListener("input", () => sync(range));
      num.addEventListener("change", () => sync(num));

      nudge.addEventListener("click", async () => {
        try {
          const res = await fetch("/api/servos/pulse", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: Number(id), pulse: 1600, time_ms: 350 }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(formatDetail(data.detail || res.statusText));
          await new Promise((r) => setTimeout(r, 400));
          const res2 = await fetch("/api/servos/pulse", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: Number(id), pulse: 1500, time_ms: 350 }),
          });
          const data2 = await res2.json().catch(() => ({}));
          if (!res2.ok) throw new Error(formatDetail(data2.detail || res2.statusText));
          setStatus(`已点动 ID${id}`, "ok");
        } catch (err) {
          setStatus(`点动失败: ${err.message || err}`, "err");
          showToast(err.message || String(err), { title: "舵机点动失败", kind: "err" });
        }
      });

      row.append(name, range, num, nudge);
      servoFields.appendChild(row);
      servoNumInputs[id] = num;
      servoRangeInputs[id] = range;
      syncServoRowLimit(id);
    }
  }

  function readServoDeviations() {
    const out = {};
    for (const [id, input] of Object.entries(servoNumInputs)) {
      const v = Number(input.value);
      out[id] = Number.isFinite(v) ? Math.max(-100, Math.min(100, v)) : 0;
    }
    return out;
  }

  async function loadServos() {
    if (!servoHint) return;
    try {
      const res = await fetch("/api/servos");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        servoHint.textContent = formatDetail(data.detail || "无法读取舵机偏差");
        return;
      }
      servoHint.textContent = data.hint || "可手动调整腿部舵机偏差";
      const legend = data.legend || [];
      const deviations = data.deviations || data.live || data.file || {};
      renderServoFields(legend, deviations);
    } catch (err) {
      servoHint.textContent = String(err.message || err);
    }
  }

  async function postServoDeviation(save) {
    const res = await fetch("/api/servos/deviation", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ deviations: readServoDeviations(), save: !!save }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw Object.assign(new Error(formatDetail(data.detail || res.statusText)), {
        title: save ? "保存偏差失败" : "应用偏差失败",
      });
    }
    if (data.applied) {
      for (const [id, val] of Object.entries(data.applied)) {
        if (servoNumInputs[id]) {
          servoNumInputs[id].value = String(val);
          if (servoRangeInputs[id]) servoRangeInputs[id].value = String(val);
          syncServoRowLimit(id);
        }
      }
    }
    return data;
  }

  function fillActions(list) {
    actions = list || [];
    actionsList.innerHTML = "";
    if (!actions.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.style.padding = "10px";
      empty.textContent = "无动作（请先加载 Agent）";
      actionsList.appendChild(empty);
      return;
    }

    for (const action of actions) {
      const row = document.createElement("div");
      row.className = "action-row";

      const head = document.createElement("div");
      head.className = "action-row-head";

      const name = document.createElement("div");
      name.className = "action-name";
      name.textContent = action.action;
      name.title = `${action.function} · ${action.kind || "?"} · 默认 ${action.cost_time_sec}s`;

      const timesInput = document.createElement("input");
      timesInput.type = "number";
      timesInput.min = "1";
      timesInput.step = "1";
      timesInput.value = "1";
      timesInput.title = "执行次数";
      timesInput.className = "action-times";

      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "btn-add";
      addBtn.textContent = "+";
      addBtn.title = "加入队列";

      head.append(name, timesInput, addBtn);

      const paramSpecs = actionParams(action);
      const paramsWrap = document.createElement("div");
      paramsWrap.className = "action-params";
      /** @type {Map<string, HTMLInputElement>} */
      const inputsByName = new Map();

      for (const p of paramSpecs) {
        const field = document.createElement("label");
        field.className = "action-param";
        const lab = document.createElement("span");
        lab.textContent = p.label || p.name;
        const input = document.createElement("input");
        input.type = "number";
        input.dataset.param = p.name;
        if (p.step != null) input.step = String(p.step);
        if (p.min != null) input.min = String(p.min);
        if (p.max != null) input.max = String(p.max);
        input.value = p.default ?? 0;
        input.title = `${p.name}${p.label ? ` · ${p.label}` : ""}`;
        field.append(lab, input);
        paramsWrap.appendChild(field);
        inputsByName.set(p.name, input);
      }

      if (!paramSpecs.length) {
        const none = document.createElement("span");
        none.className = "hint";
        none.textContent = "无可调参数";
        paramsWrap.appendChild(none);
      }

      const enqueue = () => {
        const params = collectParams(paramSpecs, inputsByName);
        const times = Number(timesInput.value);
        queue.enqueue(action, params, times);
        setStatus(`已入队: ${action.action}`, "ok");
      };

      addBtn.addEventListener("click", enqueue);
      name.addEventListener("dblclick", enqueue);

      row.append(head, paramsWrap);
      actionsList.appendChild(row);
    }
  }

  actionsToggle.addEventListener("click", () => {
    const open = actionsToggle.getAttribute("aria-expanded") === "true";
    actionsToggle.setAttribute("aria-expanded", open ? "false" : "true");
    actionsBody.classList.toggle("collapsed", open);
  });

  if (stanceToggle && stanceBody) {
    stanceToggle.addEventListener("click", () => {
      const open = stanceToggle.getAttribute("aria-expanded") === "true";
      stanceToggle.setAttribute("aria-expanded", open ? "false" : "true");
      stanceBody.classList.toggle("collapsed", open);
    });
  }

  if (servoToggle && servoBody) {
    servoToggle.addEventListener("click", () => {
      const open = servoToggle.getAttribute("aria-expanded") === "true";
      servoToggle.setAttribute("aria-expanded", open ? "false" : "true");
      servoBody.classList.toggle("collapsed", open);
    });
  }

  if (servoReload) {
    servoReload.addEventListener("click", async () => {
      servoReload.disabled = true;
      try {
        await loadServos();
        setStatus("已读取舵机偏差", "ok");
      } catch (err) {
        setStatus(`读取失败: ${err.message || err}`, "err");
      } finally {
        servoReload.disabled = false;
      }
    });
  }

  if (servoApply) {
    servoApply.addEventListener("click", async () => {
      servoApply.disabled = true;
      try {
        await postServoDeviation(false);
        setStatus("偏差已应用（未写入板卡）", "ok");
        showToast("已应用偏差，观察站立是否改善", { title: "舵机偏差", kind: "ok" });
      } catch (err) {
        setStatus(`应用失败: ${err.message || err}`, "err");
        showToast(err.message || String(err), { title: err.title || "应用失败", kind: "err" });
      } finally {
        servoApply.disabled = false;
      }
    });
  }

  if (servoSave) {
    servoSave.addEventListener("click", async () => {
      servoSave.disabled = true;
      try {
        await postServoDeviation(true);
        setStatus("偏差已保存到控制板", "ok");
        showToast("已保存偏差到板卡", { title: "舵机偏差", kind: "ok" });
      } catch (err) {
        setStatus(`保存失败: ${err.message || err}`, "err");
        showToast(err.message || String(err), { title: err.title || "保存失败", kind: "err" });
      } finally {
        servoSave.disabled = false;
      }
    });
  }

  if (servoResetMid) {
    servoResetMid.addEventListener("click", async () => {
      servoResetMid.disabled = true;
      try {
        const res = await fetch("/api/servos/reset", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(formatDetail(data.detail || res.statusText));
        setStatus("已复位舵机到 1500", "ok");
      } catch (err) {
        setStatus(`复位失败: ${err.message || err}`, "err");
        showToast(err.message || String(err), { title: "复位舵机失败", kind: "err" });
      } finally {
        servoResetMid.disabled = false;
      }
    });
  }

  if (servoGoHome) {
    servoGoHome.addEventListener("click", async () => {
      servoGoHome.disabled = true;
      try {
        const res = await fetch("/api/servos/go_home", { method: "POST" });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(formatDetail(data.detail || res.statusText));
        setStatus("go_home 完成", "ok");
      } catch (err) {
        setStatus(`go_home 失败: ${err.message || err}`, "err");
        showToast(err.message || String(err), { title: "go_home 失败", kind: "err" });
      } finally {
        servoGoHome.disabled = false;
      }
    });
  }

  if (servoStand) {
    servoStand.addEventListener("click", async () => {
      servoStand.disabled = true;
      try {
        await queue.enqueue(
          { action: "站立", function: "stand", cost_time_sec: 1.5 },
          {},
          1
        );
        setStatus("站立已入队", "ok");
      } catch (err) {
        setStatus(`站立失败: ${err.message || err}`, "err");
      } finally {
        servoStand.disabled = false;
      }
    });
  }

  if (stanceApply) {
    stanceApply.addEventListener("click", async () => {
      stanceApply.disabled = true;
      try {
        await applyStance(readStanceForm());
        setStatus("站姿已应用（后续行走将沿用）", "ok");
        showToast("已发布站姿；请观察四足是否贴地", { title: "站姿标定", kind: "ok" });
      } catch (err) {
        setStatus(`站姿失败: ${err.message || err}`, "err");
        showToast(err.message || String(err), {
          title: err.title || "站姿应用失败",
          kind: "err",
        });
      } finally {
        stanceApply.disabled = false;
      }
    });
  }

  if (stanceReset) {
    stanceReset.addEventListener("click", async () => {
      renderStanceFields(STANCE_DEFAULTS);
      stanceReset.disabled = true;
      try {
        await applyStance(STANCE_DEFAULTS);
        setStatus("已恢复默认站姿", "ok");
      } catch (err) {
        setStatus(`恢复失败: ${err.message || err}`, "err");
        showToast(err.message || String(err), { title: "恢复默认站姿失败", kind: "err" });
      } finally {
        stanceReset.disabled = false;
      }
    });
  }

  if (actionsResize) {
    let dragging = false;
    let startY = 0;
    let startH = 0;

    const onMove = (ev) => {
      if (!dragging) return;
      const dy = ev.clientY - startY;
      const next = Math.min(MAX_H, Math.max(MIN_H, startH + dy));
      actionsList.style.height = `${next}px`;
    };
    const onUp = () => {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove("resizing");
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      const h = parseFloat(actionsList.style.height);
      if (Number.isFinite(h)) localStorage.setItem(HEIGHT_KEY, String(Math.round(h)));
    };

    actionsResize.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      dragging = true;
      startY = ev.clientY;
      startH = actionsList.getBoundingClientRect().height;
      document.body.classList.add("resizing");
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    });
  }

  queueClear.addEventListener("click", () => queue.clear());

  queue.onChange = (snapshot) => {
    queueList.innerHTML = "";
    if (!snapshot.length) {
      queueEmpty.classList.remove("hidden");
      return;
    }
    queueEmpty.classList.add("hidden");
    for (const item of snapshot) {
      const li = document.createElement("li");
      li.className = "queue-item" + (item.status === "running" ? " running" : "");
      const left = document.createElement("span");
      left.textContent =
        item.status === "running" ? `▶ ${item.label}` : item.label;
      const meta = document.createElement("span");
      meta.className = "meta";
      const paramText = formatParamsSummary(item.params);
      meta.textContent = paramText
        ? `${paramText} · ${item.remaining}/${item.times} · ${item.cost}s`
        : `${item.remaining}/${item.times} · ${item.cost}s`;
      meta.title = paramText || "";
      li.append(left, meta);
      queueList.appendChild(li);
    }
  };
  queue.onChange(queue.snapshot);

  queue.onError = (err, item) => {
    const msg = `${item?.label || ""} ${err.message || err}`.trim();
    setStatus(`执行失败: ${msg}`, "err");
    showToast(msg, { title: "动作执行失败", kind: "err" });
  };
  queue.onSuccess = (item, result) => {
    const ok = result && result.ok !== false;
    setStatus(
      ok ? `完成: ${item.label}` : `失败: ${item.label}`,
      ok ? "ok" : "err"
    );
  };

  async function refreshAgents() {
    try {
      const res = await fetch("/api/agents");
      const data = await res.json();
      const list = data.agents || [];
      const prev = agentSelect.value;
      agentSelect.innerHTML = "";
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = list.length ? "选择 *_agent…" : "未发现 agent";
      agentSelect.appendChild(placeholder);
      for (const a of list) {
        const opt = document.createElement("option");
        opt.value = a.name;
        opt.textContent = a.name;
        agentSelect.appendChild(opt);
      }
      if (prev && list.some((a) => a.name === prev)) {
        agentSelect.value = prev;
      } else if (list.some((a) => a.name === "sim_agent")) {
        agentSelect.value = "sim_agent";
      }
    } catch (err) {
      showToast(String(err.message || err), { title: "列举 Agent 失败", kind: "err" });
    }
  }

  async function loadSelectedAgent() {
    const name = agentSelect.value;
    if (!name) {
      showToast("请先在右上角选择 *_agent", { title: "未选择 Agent", kind: "err" });
      return;
    }
    agentLoadBtn.disabled = true;
    healthText.textContent = `加载 ${name}…`;
    setStatus(`加载 ${name}…`);
    try {
      const res = await fetch("/api/agents/load", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = formatDetail(data.detail || data.message || res.statusText);
        const title = data.error_kind || "加载 Agent 失败";
        throw Object.assign(new Error(detail), { title, raw: data });
      }

      // Connect failure after partial load: backend may return ok:false with connect_error.
      if (data.ok === false || data.connect_error) {
        const detail = formatDetail(
          data.connect_error || data.detail || "连接失败（proxy.ip）"
        );
        showToast(detail, {
          title: data.error_kind || "Agent 连接失败",
          kind: "err",
          durationMs: 12000,
        });
      }

      robot = data.robot || {};
      const host = robot.robot_host || robot.ip || "";
      fillActions((await (await fetch("/api/actions")).json()).actions || []);
      await loadStance();
      if (name === "ppi_agent") {
        await loadServos();
      }
      robotMeta.textContent = `agent ${name} · ip ${host || "?"} · mode ${data.mode || "?"}`;
      if (hintBar) {
        hintBar.textContent =
          name === "sim_agent"
            ? "sim_agent · /sim_dog/command → 本地仿真"
            : "ppi_agent · 先手动调舵机偏差，再测运动";
      }
      if (!data.connect_error) {
        setStatus(`已加载 ${name}（${data.actions || 0} 个动作）· ip ${host}`, "ok");
      } else {
        setStatus(`已加载 ${name}，但连接失败`, "err");
      }
      if (typeof onAgentLoaded === "function") onAgentLoaded(data);
      await refreshHealth();
    } catch (err) {
      healthDot.className = "dot err";
      healthText.textContent = `加载失败`;
      const msg = err.message || String(err);
      setStatus(`加载失败: ${msg}`, "err");
      showToast(msg, {
        title: err.title || "加载 Agent 失败",
        kind: "err",
        durationMs: 12000,
      });
    } finally {
      agentLoadBtn.disabled = false;
    }
  }

  agentLoadBtn.addEventListener("click", loadSelectedAgent);

  async function refreshHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      const rosOk = !!(data.ros && data.ros.ok);
      const videoOk = !!(data.video && data.video.ok);
      healthDot.className = "dot";
      if (!data.agent) {
        healthDot.classList.add("err");
        healthText.textContent = "未加载 Agent";
      } else if (data.agent === "sim_agent") {
        if (rosOk && videoOk) {
          healthDot.classList.add("ok");
          healthText.textContent = "sim 网关 + 头载相机正常";
        } else if (rosOk) {
          healthDot.classList.add("warn");
          healthText.textContent = "sim 网关正常 · 请打开仿真页以生成摄像头";
        } else {
          healthDot.classList.add("err");
          healthText.textContent = "sim 未连通 · 请先启动 tests/sim";
        }
      } else if (data.mode === "mock") {
        healthDot.classList.add("warn");
        healthText.textContent = "mock · 队列可演示，无真机";
      } else if (rosOk && videoOk) {
        healthDot.classList.add("ok");
        healthText.textContent = "rosbridge + 视频正常";
      } else if (rosOk || videoOk) {
        healthDot.classList.add("warn");
        healthText.textContent = `部分可用 · ros ${rosOk ? "ok" : "no"} · cam ${videoOk ? "ok" : "no"}`;
      } else {
        healthDot.classList.add("err");
        healthText.textContent = "未连接 · 检查机器人与前置节点";
      }
      const host = data.robot_host || robot.robot_host || robot.ip;
      robotMeta.textContent = `agent ${data.agent || "?"} · ip ${host || "?"} · mode ${data.mode}`;
    } catch (err) {
      healthDot.className = "dot err";
      healthText.textContent = "health 请求失败";
      showToast(String(err.message || err), { title: "健康检查失败", kind: "err" });
    }
  }

  fillActions([]);
  renderStanceFields(STANCE_DEFAULTS);
  refreshAgents();
  refreshHealth();
  setInterval(refreshHealth, 5000);

  return { refreshAgents, refreshHealth, fillActions, setStatus, loadStance, loadServos };
}

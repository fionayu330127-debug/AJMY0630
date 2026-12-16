"use strict";

/**
 * Agimia ERP AI-video mix-engine adapter.
 *
 * Drop this file next to the module (recommended:
 *   modules/ai-video-system/mixEngine.js
 * ) and call it from server.js inside the existing POST /api/ai-video/mix-jobs
 * / runMixJob path. Do not replace auth, the material store, or other routes.
 *
 * See ../README-INTEGRATION.md and ./SERVER-JS-PATCH.md.
 */

const fs = require("fs");
const os = require("os");
const path = require("path");
const { spawn } = require("child_process");

const DEFAULT_WIN_PYTHON = "C:\\Python311\\python.exe";
const DEFAULT_DURATION_MIN = 3;
const DEFAULT_DURATION_MAX = 300;

function moduleRoot(explicit) {
  if (explicit) return path.resolve(explicit);
  if (process.env.AI_VIDEO_MODULE_DIR) return path.resolve(process.env.AI_VIDEO_MODULE_DIR);
  // This file lives at modules/ai-video-system/mixEngine.js after install.
  return path.resolve(__dirname);
}

function resolveEngineDir(explicitModuleRoot) {
  if (process.env.AI_VIDEO_ENGINE_DIR) return path.resolve(process.env.AI_VIDEO_ENGINE_DIR);
  return path.join(moduleRoot(explicitModuleRoot), "engine");
}

function resolvePython() {
  const configured = process.env.AI_VIDEO_PYTHON || process.env.AUTO_CUT_PYTHON;
  if (configured && fs.existsSync(configured)) return configured;
  if (configured) return configured;
  if (process.platform === "win32") {
    if (fs.existsSync(DEFAULT_WIN_PYTHON)) return DEFAULT_WIN_PYTHON;
    return "python";
  }
  return "python3";
}

function clampDuration(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 15;
  return Math.min(DEFAULT_DURATION_MAX, Math.max(DEFAULT_DURATION_MIN, n));
}

function normalizeNarration(mode, voice) {
  const rawMode = String(mode == null ? "off" : mode).trim().toLowerCase();
  const rawVoice = String(voice == null ? "female" : voice).trim().toLowerCase();
  if (["", "off", "none", "no", "false", "0", "不朗读"].includes(rawMode)) return "off";
  if (["male", "男", "男声", "keita"].includes(rawMode)) return "male";
  if (["female", "女", "女声", "nanami"].includes(rawMode)) return "female";
  if (["on", "true", "yes", "1", "朗读", "narrate", "narration"].includes(rawMode)) {
    return ["male", "男", "男声", "keita"].includes(rawVoice) ? "male" : "female";
  }
  return "off";
}

function materialTags(item) {
  const out = [];
  const push = (value) => {
    if (value == null) return;
    if (Array.isArray(value)) {
      value.forEach(push);
      return;
    }
    const text = String(value).trim();
    if (text && !out.includes(text)) out.push(text);
  };
  push(item && item.tags);
  push(item && item.tag);
  return out;
}

/**
 * Build the job JSON consumed by `python -m erp_mix`.
 * Folder names are passed through only as `folder` for debugging; the engine
 * does not use them as content keywords.
 */
function buildJobPayload(input) {
  const videos = (input.videos || []).map((item) => ({
    id: String(item.id),
    path: item.path,
    name: item.name || item.file_name || item.fileName || "",
    file_name: item.file_name || item.fileName || item.name || "",
    tags: materialTags(item),
    folder: item.folder || "",
    duration_sec: item.duration_sec || item.duration || 0,
    width: item.width || 0,
    height: item.height || 0,
  }));
  const music = (input.music || []).map((item) => ({
    id: String(item.id || ""),
    path: item.path,
    name: item.name || "",
    mood: item.mood || item.tag || "",
    duration_sec: item.duration_sec || item.duration || 0,
  }));
  const payload = {
    copies: (input.copies || []).map((c) => String(c).trim()).filter(Boolean),
    videos,
    music,
    music_mode: input.musicMode === "auto" ? "auto" : "manual",
    duration: clampDuration(input.duration),
    subtitle_repair: String(input.subtitleRepair || input.subtitle_repair || "auto").toLowerCase() === "none" ? "none" : "auto",
    narration: normalizeNarration(input.narration, input.narrationVoice),
    requirements: input.requirements || input.copyRequirements || "",
    themes: Array.isArray(input.themes) ? input.themes.map((t) => String(t || "")) : [],
    shot_plans: Array.isArray(input.shotPlans || input.shot_plans)
      ? (input.shotPlans || input.shot_plans)
      : [],
    work_dir: input.workDir,
    output_dir: input.outputDir,
    width: 1080,
    height: 1920,
    fps: 30,
  };
  if (input.planOnly || input.plan_only) payload.plan_only = true;
  if (Array.isArray(input.copyIndices || input.copy_indices)) {
    payload.copy_indices = (input.copyIndices || input.copy_indices).map((n) => Number(n)).filter((n) => Number.isFinite(n));
  }
  return payload;
}

function readJsonIfPresent(filePath) {
  try {
    if (!fs.existsSync(filePath)) return null;
    return JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch {
    return null;
  }
}

function waitForProcess(child, timeoutMs) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = timeoutMs
      ? setTimeout(() => {
          if (settled) return;
          settled = true;
          child.kill("SIGKILL");
          reject(new Error(`混剪引擎超时（${Math.round(timeoutMs / 1000)} 秒），已终止。`));
        }, timeoutMs)
      : null;
    child.on("error", (err) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      reject(err);
    });
    child.on("close", (code, signal) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      resolve({ code, signal });
    });
  });
}

/**
 * Run the Python engine and resolve with the manifest.
 *
 * onProgress({progress, message, status}) is optional and is fed from
 * the engine's progress.json while the process is running.
 */
async function runMixEngine(jobPayload, options = {}) {
  const engineDir = resolveEngineDir(options.moduleRoot);
  const python = options.python || resolvePython();
  const workDir = path.resolve(jobPayload.work_dir);
  const outputDir = path.resolve(jobPayload.output_dir || workDir);
  fs.mkdirSync(workDir, { recursive: true });
  fs.mkdirSync(outputDir, { recursive: true });

  const jobPath = path.join(workDir, "job.json");
  const payload = { ...jobPayload, work_dir: workDir, output_dir: outputDir };
  fs.writeFileSync(jobPath, JSON.stringify(payload, null, 2), "utf8");

  const erpMixPy = path.join(engineDir, "erp_mix.py");
  if (!fs.existsSync(erpMixPy)) {
    throw new Error(`找不到混剪引擎：${erpMixPy}。请确认已把 engine/ 放到 modules/ai-video-system/ 下。`);
  }

  const args = [erpMixPy, "--job", jobPath];
  const child = spawn(python, args, {
    cwd: engineDir,
    env: {
      ...process.env,
      AUTO_CUT_ROOT: engineDir,
      PYTHONIOENCODING: "utf-8",
      PYTHONUNBUFFERED: "1",
    },
    windowsHide: true,
  });

  let stderr = "";
  let stdout = "";
  child.stdout.on("data", (chunk) => {
    stdout += chunk.toString("utf8");
  });
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString("utf8");
  });

  const progressFile = path.join(workDir, "progress.json");
  const progressTimer = setInterval(() => {
    if (typeof options.onProgress !== "function") return;
    const snap = readJsonIfPresent(progressFile);
    if (snap) options.onProgress(snap);
  }, 1000);

  const timeoutMs = options.timeoutMs || Number(process.env.AI_VIDEO_MIX_TIMEOUT_MS) || 30 * 60 * 1000;
  let exit;
  try {
    exit = await waitForProcess(child, timeoutMs);
  } catch (err) {
    if (err && err.code === "ENOENT") {
      throw new Error(
        `找不到 Python（${python}）。Windows 请安装 Python 3.11 到 C:\\Python311\\python.exe，或设置环境变量 AI_VIDEO_PYTHON；Linux 请安装 python3。`
      );
    }
    throw err;
  } finally {
    clearInterval(progressTimer);
  }

  const manifest =
    readJsonIfPresent(path.join(outputDir, "manifest.json")) ||
    readJsonIfPresent(path.join(workDir, "manifest.json"));

  if (exit.code !== 0 || !manifest || manifest.status === "failed") {
    const fromManifest = manifest && manifest.error;
    const fromStderr = (stderr || "").trim().split(/\r?\n/).filter(Boolean).slice(-8).join("\n");
    const message =
      fromManifest ||
      fromStderr ||
      (exit.signal ? `混剪引擎被终止（${exit.signal}）` : `混剪引擎退出码 ${exit.code}`);
    const error = new Error(message);
    error.manifest = manifest;
    error.stderr = stderr;
    error.stdout = stdout;
    error.exitCode = exit.code;
    throw error;
  }

  // plan_only previews succeed with results=[] and a plan_preview array (the shot plan).
  const planOnly = Boolean(payload.plan_only || payload.planOnly);
  if (planOnly) {
    if (!Array.isArray(manifest.plan_preview)) {
      throw new Error("混剪引擎没有返回镜头表。");
    }
    return manifest;
  }

  if (!Array.isArray(manifest.results) || manifest.results.length === 0) {
    throw new Error("混剪引擎没有产出成片。");
  }
  for (const item of manifest.results) {
    if (!item.path || !fs.existsSync(item.path) || fs.statSync(item.path).size <= 0) {
      throw new Error(`成片缺失或为空：${(item && item.name) || item.path || "未知文件"}`);
    }
  }
  return manifest;
}

function publishResultFiles(manifest, { outputDir, jobId, publicPrefix }) {
  const prefix = publicPrefix || "/api/ai-video/products/file/";
  const destDir = path.resolve(outputDir);
  fs.mkdirSync(destDir, { recursive: true });
  return (manifest.results || []).map((item, index) => {
    const src = item.path;
    const ext = path.extname(src || "") || ".mp4";
    const storedName = `mix-${jobId}-${index + 1}${ext}`;
    const dest = path.join(destDir, storedName);
    if (path.resolve(src) !== dest) {
      fs.copyFileSync(src, dest);
    }
    const url = prefix.endsWith("/") ? prefix + encodeURIComponent(storedName) : `${prefix}/${encodeURIComponent(storedName)}`;
    return {
      ...item,
      id: item.id || `mix-${index + 1}`,
      name: item.name || `AI混剪_${index + 1}.mp4`,
      file: storedName,
      path: dest,
      url,
      duration: item.duration,
      duration_sec: item.duration_sec,
      copy: item.copy,
      music: item.music,
      videoIds: item.videoIds || item.clip_ids || [],
    };
  });
}

module.exports = {
  DEFAULT_WIN_PYTHON,
  moduleRoot,
  resolveEngineDir,
  resolvePython,
  clampDuration,
  normalizeNarration,
  materialTags,
  buildJobPayload,
  runMixEngine,
  publishResultFiles,
  readJsonIfPresent,
};

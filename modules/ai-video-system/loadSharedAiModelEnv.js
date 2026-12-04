'use strict';

const fs = require('node:fs');

// Only these keys are copied from modules/ai-image-system/.env.
// PORT, DATABASE_URL and other service settings are never imported.
const SHARED_AI_MODEL_ENV_KEYS = [
  'OPENAI_API_KEY',
  'OPENAI_TEXT_API_KEY',
  'OPENAI_VISION_API_KEY',
  'OPENAI_IMAGE_API_KEY',
  'OPENAI_BASE_URL',
  'OPENAI_IMAGE_BASE_URL',
  'OPENAI_TEXT_MODEL',
  'OPENAI_VISION_MODEL',
  'OPENAI_TEXT_FALLBACK_MODELS',
  'OPENAI_IMAGE_MODEL',
  'CCTQ_IMAGE',
];

const DEFAULT_TEXT_MODEL = 'gpt-4o-mini';
const DEFAULT_TEXT_FALLBACK_MODELS = 'gpt-5.6-luna,gpt-5.6-sol,gpt-5.6-terra';

function stripQuotes(value) {
  const text = String(value ?? '').trim();
  if (
    (text.startsWith('"') && text.endsWith('"') && text.length >= 2)
    || (text.startsWith("'") && text.endsWith("'") && text.length >= 2)
  ) {
    return text.slice(1, -1);
  }
  return text;
}

function parseEnvFile(text) {
  const parsed = {};
  for (const rawLine of String(text || '').split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq <= 0) continue;
    const name = line.slice(0, eq).trim().replace(/^export\s+/, '');
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) continue;
    parsed[name] = stripQuotes(line.slice(eq + 1));
  }
  return parsed;
}

function loadSharedAiModelEnv(envPath, env = process.env) {
  if (!envPath || !fs.existsSync(envPath)) {
    return { loaded: false, applied: [] };
  }
  const parsed = parseEnvFile(fs.readFileSync(envPath, 'utf8'));
  const applied = [];
  for (const key of SHARED_AI_MODEL_ENV_KEYS) {
    const value = String(parsed[key] || '').trim();
    if (!value) continue;
    if (String(env[key] || '').trim()) continue;
    env[key] = value;
    applied.push(key);
  }
  return { loaded: true, applied };
}

function getAiTextModelConfig(env = process.env) {
  const apiKey = String(env.OPENAI_TEXT_API_KEY || env.OPENAI_API_KEY || '').trim();
  const baseURL = String(env.OPENAI_BASE_URL || '').trim();
  const configuredModel = String(env.OPENAI_TEXT_MODEL || DEFAULT_TEXT_MODEL).trim() || DEFAULT_TEXT_MODEL;
  const fallbackModels = String(env.OPENAI_TEXT_FALLBACK_MODELS || DEFAULT_TEXT_FALLBACK_MODELS)
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
  const models = [...new Set([configuredModel, ...fallbackModels])];
  return { apiKey, baseURL, configuredModel, fallbackModels, models };
}

function describeMissingAiTextModelConfig() {
  return '未配置文案模型接口：请在 ERP 根目录 .env 或 modules/ai-image-system/.env 中设置 OPENAI_TEXT_API_KEY（或 OPENAI_API_KEY），以及 CCTQ 中转站的 OPENAI_BASE_URL，然后重启服务。';
}

function describeCopyFissionError(error, config = getAiTextModelConfig()) {
  const status = Number(error?.status || error?.statusCode || 0);
  const raw = String(error?.message || '').trim();
  const modelHint = (config.models && config.models.length)
    ? config.models.join('、')
    : (config.configuredModel || '未配置');

  if (status === 401 || status === 403) {
    return '文案模型鉴权失败，请检查 OPENAI_TEXT_API_KEY（或 OPENAI_API_KEY）是否与 CCTQ 中转站一致';
  }
  if (status === 429) {
    return '文案模型额度或频率受限，请稍后重试';
  }
  if (
    status === 404
    || /model.*?not found|does not exist|unknown model|invalid model|找不到.*模型/i.test(raw)
  ) {
    return `找不到文案模型接口：当前模型（${modelHint}）在已配置的 API 地址上不可用。请把 OPENAI_TEXT_MODEL（及 OPENAI_TEXT_FALLBACK_MODELS）改成 CCTQ 中转站提供的模型名，并确认 OPENAI_BASE_URL 指向中转站。`;
  }
  if (status === 503) {
    return '当前文案模型没有可用通道，请检查 OPENAI_TEXT_MODEL 或备用模型是否为 CCTQ 中转站支持的模型';
  }
  if (!config.baseURL) {
    return `文案生成失败：未配置 OPENAI_BASE_URL，请求可能未走到 CCTQ 中转站。${raw || '模型服务异常'}`;
  }
  return `文案生成失败：${raw || '模型服务异常'}`;
}

module.exports = {
  SHARED_AI_MODEL_ENV_KEYS,
  parseEnvFile,
  loadSharedAiModelEnv,
  getAiTextModelConfig,
  describeMissingAiTextModelConfig,
  describeCopyFissionError,
};

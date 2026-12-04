'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {
  parseEnvFile,
  loadSharedAiModelEnv,
  getAiTextModelConfig,
  describeMissingAiTextModelConfig,
  describeCopyFissionError,
} = require('./loadSharedAiModelEnv');

const parsed = parseEnvFile([
  '# comment',
  'PORT=9999',
  'OPENAI_TEXT_API_KEY="sk-test"',
  "OPENAI_BASE_URL='https://www.cctq.ai/v1'",
  'OPENAI_TEXT_MODEL=gpt-5.6-luna',
  'DATABASE_URL=should-not-matter',
  '',
].join('\n'));
assert.equal(parsed.PORT, '9999');
assert.equal(parsed.OPENAI_TEXT_API_KEY, 'sk-test');
assert.equal(parsed.OPENAI_BASE_URL, 'https://www.cctq.ai/v1');

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ai-model-env-'));
const envPath = path.join(dir, '.env');
fs.writeFileSync(envPath, [
  'PORT=3002',
  'DATABASE_URL=postgres://example/db',
  'OPENAI_TEXT_API_KEY=from-image',
  'OPENAI_BASE_URL=https://www.cctq.ai/v1',
  'OPENAI_TEXT_MODEL=gpt-5.6-luna',
].join('\n'));

const env = { PORT: '3001', OPENAI_TEXT_API_KEY: '' };
const result = loadSharedAiModelEnv(envPath, env);
assert.equal(result.loaded, true);
assert.deepEqual(result.applied.sort(), [
  'OPENAI_BASE_URL',
  'OPENAI_TEXT_API_KEY',
  'OPENAI_TEXT_MODEL',
].sort());
assert.equal(env.PORT, '3001');
assert.equal(env.DATABASE_URL, undefined);
assert.equal(env.OPENAI_TEXT_API_KEY, 'from-image');
assert.equal(env.OPENAI_BASE_URL, 'https://www.cctq.ai/v1');

const already = { OPENAI_TEXT_API_KEY: 'keep-root', OPENAI_BASE_URL: '' };
loadSharedAiModelEnv(envPath, already);
assert.equal(already.OPENAI_TEXT_API_KEY, 'keep-root');
assert.equal(already.OPENAI_BASE_URL, 'https://www.cctq.ai/v1');

assert.equal(loadSharedAiModelEnv(path.join(dir, 'missing.env'), {}).loaded, false);

const cfg = getAiTextModelConfig({
  OPENAI_TEXT_API_KEY: 'k',
  OPENAI_BASE_URL: 'https://www.cctq.ai/v1',
  OPENAI_TEXT_MODEL: 'gpt-5.6-luna',
  OPENAI_TEXT_FALLBACK_MODELS: 'gpt-5.6-sol, gpt-5.6-terra',
});
assert.equal(cfg.apiKey, 'k');
assert.equal(cfg.baseURL, 'https://www.cctq.ai/v1');
assert.deepEqual(cfg.models, ['gpt-5.6-luna', 'gpt-5.6-sol', 'gpt-5.6-terra']);

const missing = describeMissingAiTextModelConfig();
assert.match(missing, /未配置文案模型接口/);
assert.match(missing, /OPENAI_TEXT_API_KEY/);
assert.match(missing, /OPENAI_BASE_URL/);

const notFound = describeCopyFissionError({ status: 404, message: 'model not found' }, cfg);
assert.match(notFound, /找不到文案模型接口/);
assert.match(notFound, /gpt-5.6-luna/);

const noBase = describeCopyFissionError({ message: 'connect ECONNREFUSED' }, { ...cfg, baseURL: '' });
assert.match(noBase, /未配置 OPENAI_BASE_URL/);

console.log('loadSharedAiModelEnv tests passed');

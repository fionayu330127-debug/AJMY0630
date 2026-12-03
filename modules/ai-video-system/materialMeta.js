'use strict';

const path = require('node:path');

const MAX_MATERIAL_NAME = 200;
const MAX_TAG_NAME = 30;

function basenameOnly(name) {
  const raw = String(name || '').replace(/\\/g, '/');
  const base = path.posix.basename(raw).trim();
  return base;
}

function displayNameFromUpload({ originalFileName, providedName } = {}) {
  const provided = String(providedName || '').trim();
  if (provided) return provided.slice(0, MAX_MATERIAL_NAME);
  const original = basenameOnly(originalFileName);
  return (original || '未命名').slice(0, MAX_MATERIAL_NAME);
}

function applyMaterialUpdate(material, payload = {}) {
  if (!material) {
    const error = new Error('素材不存在');
    error.statusCode = 404;
    throw error;
  }
  const next = { ...material };
  if (Object.prototype.hasOwnProperty.call(payload, 'name')) {
    const name = String(payload.name || '').trim();
    if (!name) {
      const error = new Error('素材名称不能为空');
      error.statusCode = 400;
      throw error;
    }
    if (name.length > MAX_MATERIAL_NAME) {
      const error = new Error('素材名称过长');
      error.statusCode = 400;
      throw error;
    }
    next.name = name;
  }
  if (Object.prototype.hasOwnProperty.call(payload, 'tag')) {
    const tag = String(payload.tag || '').trim();
    if (tag.length > MAX_TAG_NAME) {
      const error = new Error('标签名称不正确');
      error.statusCode = 400;
      throw error;
    }
    next.tag = tag;
  }
  return next;
}

module.exports = {
  MAX_MATERIAL_NAME,
  MAX_TAG_NAME,
  basenameOnly,
  displayNameFromUpload,
  applyMaterialUpdate,
};

'use strict';

const assert = require('node:assert/strict');
const {
  displayNameFromUpload,
  applyMaterialUpdate,
} = require('./materialMeta');

function run() {
  assert.equal(displayNameFromUpload({ originalFileName: '盘棍 5.mov' }), '盘棍 5.mov');
  assert.equal(displayNameFromUpload({ originalFileName: '猫窝.mp4' }), '猫窝.mp4');
  assert.equal(displayNameFromUpload({ originalFileName: String.raw`C:\tmp\盘棍 6.MOV` }), '盘棍 6.MOV');
  assert.equal(displayNameFromUpload({ originalFileName: '/uploads/scene/开箱_产品外观01.mp4' }), '开箱_产品外观01.mp4');
  assert.equal(
    displayNameFromUpload({ originalFileName: 'ignored.mp4', providedName: '  展示细节.mp4  ' }),
    '展示细节.mp4',
  );
  assert.equal(displayNameFromUpload({ originalFileName: '' }), '未命名');
  assert.ok(!displayNameFromUpload({ originalFileName: '盘棍 5.mov' }).includes('_____'));
  assert.ok(!/^[\da-f-]{36}-/i.test(displayNameFromUpload({ originalFileName: '盘棍 5.mov' })));

  const stored = {
    id: '11111111-2222-3333-4444-555555555555',
    name: '_____5.mov',
    file_name: '11111111-2222-3333-4444-555555555555-_____5.mov',
    type: 'video',
    tag: '开箱',
    folder: '盘棍',
    url: '/api/ai-video/files/video/old',
  };
  const updated = applyMaterialUpdate(stored, { name: '盘棍 5.mov', tag: '展示' });
  assert.equal(updated.name, '盘棍 5.mov');
  assert.equal(updated.tag, '展示');
  assert.equal(updated.file_name, stored.file_name);
  assert.equal(updated.id, stored.id);
  assert.equal(updated.url, stored.url);

  assert.equal(applyMaterialUpdate(stored, { tag: '  ' }).tag, '');
  assert.throws(() => applyMaterialUpdate(stored, { name: '   ' }), /素材名称不能为空/);
  assert.throws(() => applyMaterialUpdate(null, { name: 'x' }), /素材不存在/);
  console.log('materialMeta smoke tests passed');
}

run();

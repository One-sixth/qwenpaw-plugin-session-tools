/**
 * 前端 getLocator 纯函数单测（直接加载 frontend/index.js 的真实源码块）。
 * 跑法：node test_frontend_locator.js
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const src = fs.readFileSync(path.join(__dirname, 'frontend', 'index.js'), 'utf8');
const start = src.indexOf('  function _cleanLocatorStr(v) {');
const end = src.indexOf('\n  /**', start);
assert(start >= 0 && end > start, 'getLocator 源码块未找到');
const getLocator = new Function(src.slice(start, end) + '\nreturn getLocator;')();

const CID = '173c40e6-c13c-4b0a-88df-1a3b750d13bd';
const pos = (turn_id, ordinal = 0) => ({ qwenpaw_transcript_position: { turn_id, turn_seq: 11, ordinal } });
const bubble = (inputMeta, outputMeta) => ({
  data: {
    input: inputMeta ? [{ metadata: inputMeta }] : [],
    output: outputMeta ? [{ metadata: outputMeta }] : [],
  },
});

// 新会话 user 气泡：顶层 cid + client: 前缀 turn_id
assert.deepStrictEqual(
  getLocator(bubble({ qwenpaw_client_message_id: CID, ...pos(`client:${CID}`) }, null)),
  { client_message_id: CID, turn_id: `client:${CID}` },
);

// 新会话助手气泡：仅 turn_id 剥 client: 前缀
assert.deepStrictEqual(
  getLocator(bubble(null, pos(`client:${CID}`, 1))),
  { client_message_id: CID, turn_id: `client:${CID}` },
);

// legacy user 气泡：cid 藏在嵌套 metadata.metadata，turn_id 原样
assert.deepStrictEqual(
  getLocator(bubble({ metadata: { qwenpaw_client_message_id: CID }, ...pos('legacy:11') }, null)),
  { client_message_id: CID, turn_id: 'legacy:11' },
);

// legacy 助手气泡：无 cid，仅 turn_id 原样
assert.deepStrictEqual(
  getLocator(bubble(null, pos('legacy:11', 1))),
  { client_message_id: null, turn_id: 'legacy:11' },
);

// regenerate: / delivery_id: 形态不剥前缀
assert.deepStrictEqual(
  getLocator(bubble(null, pos(`regenerate:${CID}:abc123`, 1))),
  { client_message_id: null, turn_id: `regenerate:${CID}:abc123` },
);
assert.deepStrictEqual(
  getLocator(bubble(null, pos('delivery_id:xyz', 1))),
  { client_message_id: null, turn_id: 'delivery_id:xyz' },
);

// metadata.metadata=null、空白字符串、空 input/output、ctx=null 均安全
assert.deepStrictEqual(
  getLocator(bubble({ metadata: null, ...pos('   ') }, null)),
  { client_message_id: null, turn_id: null },
);
assert.deepStrictEqual(
  getLocator(bubble({ qwenpaw_client_message_id: '  ', ...pos(' legacy:11 ') }, null)),
  { client_message_id: null, turn_id: 'legacy:11' },
);
assert.deepStrictEqual(getLocator(bubble(null, null)), { client_message_id: null, turn_id: null });
assert.deepStrictEqual(getLocator(null), { client_message_id: null, turn_id: null });
assert.deepStrictEqual(getLocator({}), { client_message_id: null, turn_id: null });

// 顶层/嵌套 cid 带 client: 前缀时对称剥取
assert.deepStrictEqual(
  getLocator(bubble({ qwenpaw_client_message_id: `client:${CID}`, ...pos(`client:${CID}`) }, null)),
  { client_message_id: CID, turn_id: `client:${CID}` },
);

// 同一消息对象优先：input[0] 的 cid 不与 output[0] 的 turn_id 跨元素组合
assert.deepStrictEqual(
  getLocator(bubble({ qwenpaw_client_message_id: CID }, pos('legacy:11', 1))),
  { client_message_id: CID, turn_id: null },
);

console.log('getLocator: 13 cases OK');

// 会话历史恢复映射（spec 2026-11-19 §2.3）：LLM 形态持久化 messages → AIChatPanel 消息描述符。
// 零 import 零依赖（node 无 Vue 环境，行为测试直接 import；同 format.js 先例）。
//
// 输出形状：[{ role:'user'|'assistant', blocks:[Block], messageId?: string, citations?: array, interrupted?: true }
//           | { role:'inject', label, content, expanded:false }]
// messageId 来源：done 行 id 或 interrupted 行 message_id（r8 身份戳，反馈键双职）。
// Block = {type:'text',text} | {type:'tool',id,name,args,result,status,expanded:false}
//        | {type:'thinking',text,expanded:false}
// status ∈ 'done'|'error'|'rejected'。tool 块字段形状对齐 live currentTurn
// （AIChatPanel.js:281）；恢复行不带 meta（已知降级：摘要走 toolResultSummary 原文首行，a24e72ac）。
// 孤儿 tool_call（刷新掐断 SSE 的残缺尾部）封盘时落 error——服务端合法性由既有
// runtime._ensure_tool_results（runtime.py:105）兜底，前端不重演该逻辑。

// 全隐藏提醒前缀（与 DocPathUserReminder._PREFIX、ProposalUserReminder._PREFIX 同源，
// server/agent/reminders.py；共审元信息行非用户话语）：
// 内部提醒，live 从不显示，恢复也不显示。
const HIDDEN_REMINDER_PREFIXES = ['[当前打开:', '[当前共审:'];
// 注入标记前缀（context-docs-injection Task 2 CONTEXT_DOC_SPECS 标签；行形态 = 标记行\n正文）：
// user 行 → inject 折叠条描述符。四面集合同源：sessions.REMINDER_PREFIXES ↔ 本数组 ↔
// interrupts.py（import 同源）↔ reminders.py 类前缀；一致性由 tests/test_db.py 同源钉 +
// test_web_ui_audit 镜像钉 + 本模块行为测试守住。
const INJECT_REMINDER_PREFIXES = ['[个人记忆]', '[维护指南]'];
// 拒绝结果（agent 确认通道写入的 tool 结果文案）：人工拒绝逐字 + 超时自动拒前缀。
// runtime.py 确认超时按拒绝落定但文案区别于人工拒绝（LLM 须分辨「没人应答」vs「人主动拒」）；
// 恢复态只有 tool 消息文本（无 rejected 旗标），故两种拒绝文案都须判 rejected。
const REJECTED_RESULT = 'User rejected this operation.';
const AUTO_REJECTED_PREFIX = 'Operation auto-rejected:';

// 注入折叠条描述符（context-docs-injection §3.5-B）：与 chatEvents context_inject 帧
// 产出同形——label = 首行方括号内文字，content = 标记行+正文全文（与帧 content 同源同文），
// expanded:false 默认收起。不去重（终审修复 1）：「帧+行」双条在 RunHub 边界语义下
// 机械不可达；多次注入各留一条、忠实历史不合并（§3.5-B）。
function injectDescriptor(text) {
  const nl = text.indexOf('\n');
  const head = nl < 0 ? text : text.slice(0, nl);
  const end = head.indexOf(']');
  return { role: 'inject', label: end > 0 ? head.slice(1, end) : '', content: text, expanded: false };
}

function parseArgs(raw) {
  if (raw == null) return {};
  if (typeof raw === 'object') return raw;
  try { return JSON.parse(raw); } catch { return raw; }
}

export function mapHistory(raw) {
  const out = [];
  let turn = null; // 当前开段的 assistant 描述符（连续 assistant+tool 链归并，对齐 live 跨轮累积）
  let lastAssistant = null; // 本链最后一条 assistant（messageId/citations 来源：终帧）
  const toolIndex = new Map(); // tool_call_id → tool 块（tool 消息到达回填）

  function seal() {
    if (!turn) return;
    const last = lastAssistant || {};
    if (typeof last.id === 'string') turn.messageId = last.id;
    // r8（通道一 spec 2026-11-20 修订重做）：interrupted 行身份戳是 message_id
    // （非 id）——透传成 messageId，反馈守卫（!msg.streaming && msg.messageId）
    // 天然放行中断轮；行无身份戳（r8 前旧行/无锚形态）则缺席，守卫照旧拦。
    else if (typeof last.message_id === 'string') turn.messageId = last.message_id;
    if (last.citations != null) turn.citations = last.citations;
    // 空 content 且无 tool_calls 的 assistant（无终帧字段）→ 不产出空 turn。
    // 纯思考行（仅 reasoning）blocks 非空（thinking 块）→ 同样产出。
    if (turn.blocks.length || 'messageId' in turn || 'citations' in turn) out.push(turn);
    turn = null;
    lastAssistant = null;
  }

  for (const msg of raw || []) {
    if (!msg) continue;
    if (msg.role === 'user') {
      const text = msg.content == null ? '' : String(msg.content);
      if (HIDDEN_REMINDER_PREFIXES.some(p => text.startsWith(p))) continue; // 内部提醒：live 从不显示，恢复也不显示
      // 注入标记行 → 折叠条描述符（context-docs-injection §3.5-B）。先封段：恢复序
      // 条→气泡（spec §3.4）——条落前链 assistant 之后、紧邻后续 user 气泡；不封段则
      // 条浮错位（跑到前链之前）。system 行维持零产出（本期不新增分支，负向钉在案）。
      if (INJECT_REMINDER_PREFIXES.some(p => text.startsWith(p))) {
        seal();
        out.push(injectDescriptor(text));
        continue;
      }
      seal();
      out.push({ role: 'user', blocks: [{ type: 'text', text }] });
    } else if (msg.role === 'assistant') {
      if (!turn) turn = { role: 'assistant', blocks: [] };
      lastAssistant = msg;
      // 通道一（spec 2026-11-20 §3）：interrupted 透传到 turn 描述符（渲染尾注）；
      // 文本块产出规则不变（content → text 块）。完成轮无此键 → 描述符不带。
      if (msg.interrupted) turn.interrupted = true;
      // 按位置分段 thinking 块（与实时流式视图同构，chatEvents.js:95 一轮思考一块）：
      // 该 assistant 行带非空 reasoning → 在链上当前位置产一块，恢复态默认折叠
      //（expanded:false 供 toggleBlock 开合）。全链无 reasoning → 零块（旧历史零迁移）。
      if (typeof msg.reasoning === 'string' && msg.reasoning) {
        turn.blocks.push({ type: 'thinking', text: msg.reasoning, expanded: false });
      }
      if (msg.content) turn.blocks.push({ type: 'text', text: msg.content });
      for (const tc of msg.tool_calls || []) {
        // 默认 error：孤儿（无 tool 结果回填）封盘即终态；回填时改判 done/rejected
        const block = {
          type: 'tool',
          id: tc.id ?? null,
          name: (tc.function && tc.function.name) || null,
          args: parseArgs(tc.function && tc.function.arguments),
          result: null,
          status: 'error',
          expanded: false,
        };
        turn.blocks.push(block);
        if (tc.id) toolIndex.set(tc.id, block);
      }
    } else if (msg.role === 'tool') {
      const block = toolIndex.get(msg.tool_call_id);
      if (!block) continue; // 无对应 tool_call 的散 tool 行：无归属，丢
      block.result = msg.content == null ? '' : msg.content;
      const r = String(block.result);
      block.status = (r === REJECTED_RESULT || r.startsWith(AUTO_REJECTED_PREFIX)) ? 'rejected'
        : r.startsWith('Error') ? 'error' : 'done';
    }
  }
  seal();
  return out;
}

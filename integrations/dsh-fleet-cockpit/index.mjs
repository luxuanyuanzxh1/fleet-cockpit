// Native DeepSeek Harness (Cordis) Plugin for Fleet Cockpit (`project-0073`).
// Exposes 16 structured read/control/modify tools so DeepSeek Harness can operate
// and evolve every module of Fleet Cockpit independently of the `quant` DSH profile.

import { createRequire } from 'node:module';
import { realpathSync, readFileSync, writeFileSync, existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { resolve, relative, isAbsolute } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { apply as observeTasks } from './task-observer.mjs';

const runtimeRequire = createRequire(realpathSync(process.argv[1]));
const { defineTool } = await import(pathToFileURL(runtimeRequire.resolve('@deepseek-ai/dsh-tools')).href);

export const name = 'fleet-cockpit-dsh';
export const inject = ['tools'];

const PROJECT_ROOT = resolve(fileURLToPath(new URL('../..', import.meta.url)));
const GUARD_SCRIPT = resolve(PROJECT_ROOT, 'backend/agent_task_guard.py');
const COCKPIT_BASE = 'http://127.0.0.1:20002';
const STRING_OUTPUT = {
  schema: { type: 'string' },
  render: (_args, value) => [{ type: 'text', text: String(value ?? '') }],
};

async function cockpitGet(path) {
  const resp = await fetch(`${COCKPIT_BASE}${path}`, {
    headers: { Accept: 'application/json' },
    signal: AbortSignal.timeout(20000),
  });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.reason || `HTTP ${resp.status}`);
  return data;
}

async function cockpitPost(path, body = {}) {
  const resp = await fetch(`${COCKPIT_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(25000),
  });
  const data = await resp.json();
  if (!resp.ok || data.ok === false) throw new Error(data.reason || data.summary || `HTTP ${resp.status}`);
  return data;
}

function safeProjectPath(relPath) {
  if (typeof relPath !== 'string' || !relPath.trim() || relPath.includes('\0')) {
    throw new Error('无效的相对路径');
  }
  const target = resolve(PROJECT_ROOT, relPath);
  const rel = relative(PROJECT_ROOT, target);
  if (rel.startsWith('..') || isAbsolute(rel)) {
    throw new Error('越界路径被拦截：仅允许读写 project-0073-全设备与AI集群总控台 内部文件');
  }
  if (/(^|\/)(state\/.*\.sqlite|.*\.db|.*\.env)$/i.test(rel)) {
    throw new Error('禁止直接覆盖数据库或凭据文件');
  }
  return target;
}

function jsonText(obj) {
  return JSON.stringify(obj, null, 2);
}

function runGuard(args) {
  try {
    const out = execFileSync('/usr/bin/python3', ['-B', GUARD_SCRIPT, ...args], {
      encoding: 'utf8',
      timeout: 8000,
    });
    return JSON.parse(out || '{}');
  } catch (err) {
    const stdout = String(err?.stdout || '').trim();
    if (stdout) {
      try {
        return JSON.parse(stdout);
      } catch {}
    }
    return { ok: false, reason: 'guard_exec_failed', detail: String(err?.message || '').slice(0, 200) };
  }
}

export { runGuard };

export async function apply(ctx) {
  observeTasks(ctx);
  ctx.inject(['systemPrompt'], (host) =>
    host.effect(() =>
      host.systemPrompt.context({
        name: 'fleet-cockpit:concurrency-contract',
        order: 90,
        required: false,
        interpolate: false,
        text: `全设备与AI集群总控台目录：${PROJECT_ROOT}。跨 Agent 防冲突硬规则：在修改共享文件前先用 cockpit_task_locks(action="check"/"acquire") 校验是否被 Codex/WorkBuddy/其他 Agent 占用；若发生写锁冲突，不得强行覆盖，应排队等待或通过独立 Git worktree 隔离执行。修改前先重读文件，完成后释放写锁。`,
      })
    )
  );

  const toolDefs = [
    defineTool({
      name: 'cockpit_overview',
      description: '读取全设备中控台实时总览（双机健康分、告警清单、硬件负载、网络速率、拓扑节点状态）。',
      parameters: {},
      output: STRING_OUTPUT,
      execute: async () => {
        const d = await cockpitGet('/api/overview');
        return jsonText({
          health_score: d.health_score,
          alerts: d.alerts,
          book: d.book?.hardware,
          mini: { online: d.mini?.online, transport: d.mini?.probe_transport, hardware: d.mini?.hardware },
          sleepless: d.sleepless,
        });
      },
    }),
    defineTool({
      name: 'cockpit_network_hub',
      description: '查看 MacBook + Mac mini 组网状态、Tailscale 历史流量、Wi-Fi 列表与代理链路。',
      parameters: {},
      output: STRING_OUTPUT,
      execute: async () => jsonText(await cockpitGet('/api/network-hub')),
    }),
    defineTool({
      name: 'cockpit_gateway_status',
      description: '查看 21003 独立模型网关、ChatGPT OAuth 官方账号池、全量写库队列与提示词缓存优化器状态。',
      parameters: {},
      output: STRING_OUTPUT,
      execute: async () => jsonText(await cockpitGet('/api/gateway-engine')),
    }),
    defineTool({
      name: 'cockpit_switch_provider',
      description: '为指定 AI 客户端切换主力供应商（codex / claude / claude-desktop / hermes / workbuddy / dsh / gemini / pi）。',
      parameters: {
        app_type: { type: 'string', required: true, description: '客户端类型，如 codex / claude / hermes / workbuddy / dsh' },
        provider_id: { type: 'string', required: true, description: '供应商 ID，如 fandai / deepseek / zhipu / gpt-official' },
      },
      output: STRING_OUTPUT,
      execute: async ({ app_type, provider_id }) => jsonText(await cockpitPost('/api/ccswitch/switch', { app_type, provider_id })),
    }),
    defineTool({
      name: 'cockpit_set_gateway_mode',
      description: '切换指定客户端的路由模式（direct 直连 / route 路由 / stack 聚合）。',
      parameters: {
        app_type: { type: 'string', required: true, description: '客户端类型，如 codex / claude / hermes / dsh' },
        mode: { type: 'string', required: true, enum: ['direct', 'route', 'stack'], description: '路由模式' },
      },
      output: STRING_OUTPUT,
      execute: async ({ app_type, mode }) => jsonText(await cockpitPost('/api/ccswitch/set-mode', { app_type, mode })),
    }),
    defineTool({
      name: 'cockpit_usage_analytics',
      description: '查询双机模型费用、请求量、Token 用量、缓存命中率趋势与 7×24 热力矩阵。',
      parameters: {
        period: { type: 'string', enum: ['today', '7d', '30d'], default: 'today', description: '时间范围' },
      },
      output: STRING_OUTPUT,
      execute: async ({ period = 'today' } = {}) => {
        const d = await cockpitGet(`/api/ccswitch/analytics?period=${encodeURIComponent(period)}`);
        return jsonText({
          period: d.period,
          summary: d.summary,
          cache_insights: d.cache_insights,
          by_provider: (d.by_provider || []).slice(0, 8),
          by_model: (d.by_model || []).slice(0, 10),
        });
      },
    }),
    defineTool({
      name: 'cockpit_cache_optimizer',
      description: '读取或修改 21003 网关提示词缓存命中率优化器配置（prompt_cache_key、Anthropic/Qwen cache_control、会话粘性账号）。',
      parameters: {
        enabled: { type: 'boolean', description: '是否启用缓存优化器' },
        prompt_cache_key_enabled: { type: 'boolean', description: '是否注入稳定 prompt_cache_key' },
        anthropic_cache_control_enabled: { type: 'boolean', description: '是否注入 Anthropic/Qwen ephemeral 断点' },
        session_sticky_account: { type: 'boolean', description: '是否启用会话粘性账号' },
      },
      output: STRING_OUTPUT,
      execute: async (args = {}) => jsonText(await cockpitPost('/api/actions/cache-optimizer-config', args)),
    }),
    defineTool({
      name: 'cockpit_oauth_pool',
      description: '查看或同步/刷新 ChatGPT 官方 OAuth 账号池（不返回敏感 Token）。',
      parameters: {
        action: { type: 'string', enum: ['status', 'sync', 'login'], default: 'status', description: 'status=查看, sync=同步本地登录, login=拉起浏览器登录' },
      },
      output: STRING_OUTPUT,
      execute: async ({ action = 'status' } = {}) => {
        if (action === 'sync') return jsonText(await cockpitPost('/api/actions/oauth-pool-sync', {}));
        if (action === 'login') return jsonText(await cockpitPost('/api/actions/login-launch', { target_id: 'chatgpt-oauth', mode: 'oauth_add' }));
        return jsonText(await cockpitGet('/api/gateway/oauth-pool'));
      },
    }),
    defineTool({
      name: 'cockpit_login_hub',
      description: '查看全部易断 Cookie 平台（小红书/抖音/B站/夸克/飞书/钉钉/QQ邮箱/ChatGPT等）实时会话状态。',
      parameters: {},
      output: STRING_OUTPUT,
      execute: async () => jsonText(await cockpitGet('/api/login-hub')),
    }),
    defineTool({
      name: 'cockpit_launch_login',
      description: '一键拉起指定平台的登录页、本地配置脚本或 Mac mini 远程登录窗口。',
      parameters: {
        target_id: { type: 'string', required: true, description: '如 xiaohongshu / douyin / bilibili / quark / feishu / dingtalk / qq-mail / chatgpt-oauth / workbuddy / stockdb' },
        mode: { type: 'string', required: true, description: '如 web / app / script / mini_web / mini_app / oauth_add' },
      },
      output: STRING_OUTPUT,
      execute: async ({ target_id, mode }) => jsonText(await cockpitPost('/api/actions/login-launch', { target_id, mode })),
    }),
    defineTool({
      name: 'cockpit_benchmarks_and_upstream',
      description: '查看模型评测榜单、10 大厂商自动追榜与 CC Switch/Magpie 上游追更状态，可按需触发刷新。',
      parameters: {
        refresh_upstream: { type: 'boolean', default: false, description: '为 true 时立即联网检查 CC Switch 与 Magpie 最新版本' },
      },
      output: STRING_OUTPUT,
      execute: async ({ refresh_upstream = false } = {}) => {
        if (refresh_upstream) return jsonText(await cockpitPost('/api/actions/upstream-watch-run', {}));
        const [bm, up] = await Promise.all([cockpitGet('/api/benchmark-watch'), cockpitGet('/api/upstream-watch')]);
        return jsonText({ benchmark_watch: bm, upstream_watch: up });
      },
    }),
    defineTool({
      name: 'cockpit_automations_and_quant',
      description: '查看双机自动化任务状态、Hermes 定时任务与股票 8794 行情/因子库摘要。',
      parameters: {},
      output: STRING_OUTPUT,
      execute: async () => {
        const [auto, quant] = await Promise.all([cockpitGet('/api/automations'), cockpitGet('/api/quant')]);
        return jsonText({ automations_summary: auto.summary, quant_summary: quant.summary || quant.realtime_hub?.summary });
      },
    }),
    defineTool({
      name: 'cockpit_sleepless',
      description: '控制 MacBook 合盖防休眠开关（status / enable / disable）。',
      parameters: {
        action: { type: 'string', required: true, enum: ['status', 'enable', 'disable'], description: '操作类型' },
        force_lid: { type: 'boolean', default: false, description: '是否强制恢复系统休眠设置' },
      },
      output: STRING_OUTPUT,
      execute: async ({ action, force_lid = false }) => {
        if (action === 'status') return jsonText(await cockpitGet('/api/sleepless'));
        return jsonText(await cockpitPost(`/api/sleepless/${action}`, action === 'disable' ? { force_lid } : {}));
      },
    }),
    defineTool({
      name: 'cockpit_dispatch_alert',
      description: '将指定故障或排障任务派发给 MacBook Codex 或 Mac mini Hermes 处理。',
      parameters: {
        title: { type: 'string', required: true, description: '故障或排障标题' },
        detail: { type: 'string', default: '', description: '故障详情' },
        host: { type: 'string', enum: ['book', 'mini'], default: 'book', description: '目标主机' },
      },
      output: STRING_OUTPUT,
      execute: async ({ title, detail = '', host = 'book' }) =>
        jsonText(await cockpitPost('/api/actions/alert-dispatch', { title, detail, host })),
    }),
    defineTool({
      name: 'cockpit_self_heal',
      description: '触发一次双机确定性巡检与无害自愈，并返回结构化诊断结果。',
      parameters: {},
      output: STRING_OUTPUT,
      execute: async () => jsonText(await cockpitPost('/api/actions/self-heal-run', {})),
    }),
    defineTool({
      name: 'cockpit_task_locks',
      description: '查看、检查、申请或释放多 Agent 并发写锁（防止 DeepSeek Harness 与 Codex 等同时改同一份文件产生冲突）。',
      parameters: {
        action: { type: 'string', enum: ['status', 'check', 'acquire', 'release'], default: 'status', description: '写锁操作' },
        paths: { type: 'array', items: { type: 'string' }, description: '要检查或加锁的文件/目录路径列表' },
        task_id: { type: 'string', description: '任务 ID，用于关联或释放租约' },
        lease_id: { type: 'string', description: '释放指定租约 ID' },
        note: { type: 'string', description: '用途说明' },
      },
      output: STRING_OUTPUT,
      execute: async ({ action = 'status', paths = [], task_id = '', lease_id = '', note = '' } = {}) => {
        if (action === 'status') return jsonText(runGuard(['status']));
        if (action === 'check') return jsonText(runGuard(['check', '--agent', 'dsh', ...(task_id ? ['--task-id', task_id] : []), ...paths]));
        if (action === 'acquire') return jsonText(runGuard(['acquire', '--agent', 'dsh', ...(task_id ? ['--task-id', task_id] : []), ...(note ? ['--note', note] : []), ...paths]));
        return jsonText(runGuard(['release', '--agent', 'dsh', ...(lease_id ? ['--lease-id', lease_id] : []), ...(task_id ? ['--task-id', task_id] : [])]));
      },
    }),
    defineTool({
      name: 'cockpit_super_dispatch',
      description: '通过 Super Agent 总控调度指定 Agent（codex / dsh / hermes / workbuddy）与指定模型执行任务，自动做文件写锁防冲突检查。',
      parameters: {
        task: { type: 'string', required: true, description: '任务内容' },
        harness: { type: 'string', description: '可选：强制指定 Agent，如 codex / dsh / hermes / workbuddy' },
        model: { type: 'string', description: '可选：强制指定模型，如 gpt-6.1-sol / gemini-4-hydrogen / deepseek-v4-pro / hy4flash-free' },
        target_paths: { type: 'array', items: { type: 'string' }, description: '可选：涉及写入的路径列表，用于多 Agent 冲突检测' },
        execute: { type: 'boolean', default: false, description: '为 true 时立即下发执行；高风险仍需确认' },
      },
      output: STRING_OUTPUT,
      execute: async ({ task, harness = '', model = '', target_paths = [], execute = false }) =>
        jsonText(await cockpitPost('/api/actions/super-agent-dispatch', { task, harness, model, target_paths, execute, source: 'dsh-workbench' })),
    }),
    defineTool({
      name: 'cockpit_project_file',
      description: '读取或修改 project-0073 全设备中控台源码文件（仅限本项目目录，禁止覆盖数据库或凭据文件），用于基于 DeepSeek Harness 迭代改造中控台。',
      parameters: {
        action: { type: 'string', required: true, enum: ['read', 'replace'], description: '读写操作' },
        path: { type: 'string', required: true, description: '相对 project-0073 根目录的路径，如 backend/server.py 或 frontend/app.js' },
        old_text: { type: 'string', description: 'replace 模式要替换的精确旧片段' },
        new_text: { type: 'string', description: 'replace 模式的新片段' },
      },
      output: STRING_OUTPUT,
      execute: async ({ action, path, old_text = '', new_text = '' }) => {
        const target = safeProjectPath(path);
        if (!existsSync(target)) throw new Error(`文件不存在: ${path}`);
        const content = readFileSync(target, 'utf8');
        if (action === 'read') {
          return content.slice(0, 12000);
        }
        if (!old_text || !content.includes(old_text)) {
          throw new Error('未匹配到 old_text，拒绝修改');
        }
        const lockRes = runGuard(['acquire', '--agent', 'dsh', '--note', `cockpit_project_file:${path}`, target]);
        if (!lockRes.ok) {
          throw new Error(lockRes.summary || `文件写锁冲突：${path} 正被其他 Agent 占用`);
        }
        const leaseId = lockRes.lease?.lease_id || '';
        try {
          const latest = readFileSync(target, 'utf8');
          if (!latest.includes(old_text)) {
            throw new Error('文件已变化且未匹配到 old_text，拒绝覆盖');
          }
          const updated = latest.replace(old_text, new_text);
          writeFileSync(target, updated, 'utf8');
          return jsonText({ ok: true, path, lease_id: leaseId, bytes_before: latest.length, bytes_after: updated.length });
        } finally {
          if (leaseId) runGuard(['release', '--lease-id', leaseId, '--agent', 'dsh']);
        }
      },
    }),
  ];

  for (const tool of toolDefs) {
    ctx.effect(() => ctx.tools.register(tool), `fleet.tool.${tool.name}`);
  }
}

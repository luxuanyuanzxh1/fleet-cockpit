import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const OBSERVER = fileURLToPath(new URL('../../backend/harness_task_hooks.py', import.meta.url));

export function apply(ctx) {
  const observe = (sessionId, event) => {
    if (typeof sessionId !== 'string') return;
    try {
      execFileSync('/usr/bin/python3', ['-B', OBSERVER, 'dsh', event], {
        input: JSON.stringify({ session_id: sessionId }), stdio: ['pipe', 'ignore', 'ignore'], timeout: 900,
      });
    } catch {
      // A failed telemetry write must not veto an agent transition.
    }
  };
  ctx.on('agent/status', ({ agent, status }) => observe(agent?.id, status));
  ctx.on('agent/disposed', ({ agent }) => observe(agent?.id, 'idle'));
  // The pre-step hook is a decision middleware. Observe the committed step instead.
  ctx.on('session/event', (session, event) => {
    if (event?.type === 'step/start') observe(session?.id, 'agent/pre-step');
    if (event?.type === 'approval/asked' || event?.type === 'approval/decided') observe(session?.id, event.type);
  });
}

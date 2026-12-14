import assert from 'node:assert/strict';
import {Player} from '../web/player.mjs';

export async function run() {
  const originalFetch = globalThis.fetch;
  const sent = [];
  let finishFirst;
  try {
    globalThis.fetch = async (_url, options) => {
      sent.push(JSON.parse(options.body));
      if (sent.length === 1) await new Promise(resolve => { finishFirst = resolve; });
      return {ok: true, json: async () => ({})};
    };
    const ctx = {sid: 'test', abort: new AbortController(), reporting: false,
      stats: {started: true, ended: false, snapshot() { return {ended: this.ended}; }}};
    const player = Object.create(Player.prototype);
    player.current = ctx;
    player.video = {currentTime: 64};
    player.owns = value => value === ctx;
    const heartbeat = player.report();
    ctx.stats.ended = true;
    await player.report();
    finishFirst();
    await heartbeat;
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.deepEqual(sent, [{ended: false}, {ended: true}]);
    assert.equal(ctx.reporting, false);
    return {passed: 1, failed: 0, scope: 'Ended report queued behind in-flight heartbeat'};
  } finally { globalThis.fetch = originalFetch; }
}

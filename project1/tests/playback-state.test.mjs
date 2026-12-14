import assert from 'node:assert/strict';
import {PlaybackStats, Ownership} from '../web/playback-state.mjs';

export function run() {
  let t=0, passed=0;
  const s=new PlaybackStats(()=>t);
  s.waiting({paused:false,seeking:false});
  assert.equal(s.stalls,0); passed++;
  t=100; s.playing(); assert.equal(s.startupMs,100); passed++;
  t=200; s.waiting({paused:false,seeking:false});
  t=300; s.waiting({paused:false,seeking:false});
  assert.equal(s.stalls,1); passed++;
  t=400; s.pausedOrSeeking();
  t=10000; assert.equal(s.snapshot(3).stall_ms,200); passed++;
  s.waiting({paused:true,seeking:false}); assert.equal(s.stalls,1); passed++;
  s.waiting({paused:false,seeking:true}); assert.equal(s.stalls,1); passed++;
  s.playing(); t=10200; s.waiting({paused:false,seeking:false});
  t=10500; s.end();
  assert.equal(s.snapshot(64).stall_ms,500); assert.equal(s.ended,true); passed++;
  t=20000; assert.equal(s.snapshot(64).stall_ms,500); passed++;
  const ownership=new Ownership(); const old=ownership.next(); const recent=ownership.next();
  assert.equal(ownership.owns(old),false); assert.equal(ownership.owns(recent),true); passed++;
  return {passed,failed:0,scope:'Playback state: startup, stalls, pause, seek, end, stale action ownership'};
}

if (typeof process !== 'undefined' && process.argv[1]?.endsWith('playback-state.test.mjs')) console.log(JSON.stringify(run(),null,2));

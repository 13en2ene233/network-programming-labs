// Independent of the DOM so pause/seek/stall accounting can be regression tested.
export class PlaybackStats {
  constructor(now = () => performance.now()) {
    this.now = now;
    this.begin = now();
    this.started = false;
    this.startupMs = 0;
    this.stalls = 0;
    this.stallMs = 0;
    this.waitingAt = null;
    this.ended = false;
  }
  finishWait() {
    if (this.waitingAt !== null) {
      this.stallMs += Math.max(0, this.now() - this.waitingAt);
      this.waitingAt = null;
    }
  }
  playing() {
    if (!this.started) {
      this.startupMs = Math.max(0, this.now() - this.begin);
      this.started = true;
    }
    this.ended = false;
    this.finishWait();
  }
  waiting({paused, seeking}) {
    if (this.started && !this.ended && !paused && !seeking && this.waitingAt === null) {
      this.waitingAt = this.now();
      this.stalls++;
    }
  }
  pausedOrSeeking() { this.finishWait(); }
  end() { this.finishWait(); this.ended = true; }
  snapshot(position) {
    return {
      playback_seconds: Math.max(0, position || 0),
      startup_ms: this.startupMs,
      stalls: this.stalls,
      stall_ms: this.stallMs + (this.waitingAt === null ? 0 : Math.max(0, this.now() - this.waitingAt)),
      ended: this.ended,
    };
  }
}

export class Ownership {
  constructor() { this.version = 0; }
  next() { return ++this.version; }
  owns(version) { return version === this.version; }
}

from dataclasses import dataclass

MIN_RTO = 0.030
MAX_RTO = 10.0
CLOCK_GRANULARITY = 0.001


@dataclass
class AdaptiveRto:
    """Data retransmission timeout and RTT estimates, in seconds."""

    seconds: float
    srtt: float | None = None
    rttvar: float = 0.0

    def observe(self, rtt: float) -> None:
        if self.srtt is None:
            self.srtt = rtt
            self.rttvar = rtt / 2
        else:
            self.rttvar = 0.75 * self.rttvar + 0.25 * abs(self.srtt - rtt)
            self.srtt = 0.875 * self.srtt + 0.125 * rtt
        estimate = self.srtt + max(CLOCK_GRANULARITY, 4 * self.rttvar)
        self.seconds = max(MIN_RTO, min(MAX_RTO, estimate))

    def back_off(self) -> None:
        self.seconds = min(MAX_RTO, self.seconds * 2)

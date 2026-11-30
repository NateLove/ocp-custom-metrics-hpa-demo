package com.redhat.demo.latency.simulation;

/**
 * Sliding-window request-rate estimator using one-second buckets.
 * The current (partial) second is excluded so the estimate is stable.
 */
final class RequestRateEstimator {

    private final int windowSeconds;
    private final long[] counts;
    private final long[] stamps;

    RequestRateEstimator(int windowSeconds) {
        this.windowSeconds = Math.max(1, windowSeconds);
        // +1 slot for the in-progress second
        this.counts = new long[this.windowSeconds + 1];
        this.stamps = new long[this.windowSeconds + 1];
    }

    synchronized void increment() {
        long now = System.currentTimeMillis() / 1000;
        int idx = (int) (now % counts.length);
        if (stamps[idx] != now) {
            stamps[idx] = now;
            counts[idx] = 0;
        }
        counts[idx]++;
    }

    /** Requests per second over the last {@code windowSeconds} complete seconds. */
    synchronized double rate() {
        long now = System.currentTimeMillis() / 1000;
        long total = 0;
        for (int i = 1; i <= windowSeconds; i++) {
            long second = now - i;
            int idx = (int) (second % counts.length);
            if (stamps[idx] == second) {
                total += counts[idx];
            }
        }
        return (double) total / windowSeconds;
    }
}

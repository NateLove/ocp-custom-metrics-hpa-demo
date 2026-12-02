package com.redhat.demo.latency.simulation;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.bind.DefaultValue;

/**
 * Tunables for the simulated backend. See application.yaml for the model.
 *
 * @param baseLatencyMs     service time with no load
 * @param latencyPerRpsMs   extra service time per request/second this pod is receiving
 * @param jitterMs          +/- random noise
 * @param rateWindowSeconds window used to estimate this pod's request rate
 * @param maxConcurrency    hard cap on concurrent "work"; excess requests queue
 * @param cpuWorkMs         CPU-bound work per request (busy loop), for CPU-based autoscaling
 */
@ConfigurationProperties(prefix = "demo.simulation")
public record SimulationProperties(
        @DefaultValue("20") int baseLatencyMs,
        @DefaultValue("1.0") double latencyPerRpsMs,
        @DefaultValue("5") int jitterMs,
        @DefaultValue("5") int rateWindowSeconds,
        @DefaultValue("64") int maxConcurrency,
        @DefaultValue("0") double cpuWorkMs) {
}

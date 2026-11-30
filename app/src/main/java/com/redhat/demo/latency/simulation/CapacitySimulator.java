package com.redhat.demo.latency.simulation;

import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Supplier;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;

/**
 * Simulates a backend whose response time degrades as the pod gets busier.
 *
 * <pre>
 *   serviceTime = baseLatencyMs + latencyPerRpsMs * (requests/sec hitting this pod) +/- jitter
 * </pre>
 *
 * <p>Latency is (roughly) linear in per-pod load, so doubling replicas roughly halves the
 * load-dependent part of the latency. That matches the proportional assumption the HPA makes
 * ({@code desired = ceil(current * metric / target)}) and gives a stable scale-out instead of
 * flapping. A hard {@code maxConcurrency} cap adds real queueing at extreme load.
 *
 * <p>Defaults (20ms + 1ms per rps): 50 rps/pod ~ 70ms, 100 rps/pod ~ 120ms,
 * 180 rps/pod ~ 200ms (the default HPA target).
 */
@Component
public class CapacitySimulator {

    private final int maxConcurrency;
    private final Semaphore permits;
    private final RequestRateEstimator rateEstimator;
    private final AtomicInteger queued = new AtomicInteger();

    private volatile int baseLatencyMs;
    private volatile double latencyPerRpsMs;
    private volatile int jitterMs;

    public CapacitySimulator(SimulationProperties props, MeterRegistry registry) {
        this.maxConcurrency = Math.max(1, props.maxConcurrency());
        this.permits = new Semaphore(this.maxConcurrency, true);
        this.rateEstimator = new RequestRateEstimator(props.rateWindowSeconds());
        this.baseLatencyMs = Math.max(0, props.baseLatencyMs());
        this.latencyPerRpsMs = Math.max(0, props.latencyPerRpsMs());
        this.jitterMs = Math.max(0, props.jitterMs());

        Gauge.builder("app.simulation.request.rate", rateEstimator, RequestRateEstimator::rate)
                .description("Estimated requests/sec hitting this pod (drives simulated latency)")
                .register(registry);
        Gauge.builder("app.simulation.queue.depth", queued, AtomicInteger::get)
                .description("Requests waiting for a free simulated worker")
                .register(registry);
        Gauge.builder("app.simulation.busy.workers", this, s -> s.maxConcurrency - s.permits.availablePermits())
                .description("Simulated workers currently busy")
                .register(registry);
        Gauge.builder("app.simulation.max.concurrency", this, s -> s.maxConcurrency)
                .description("Simulated workers per pod")
                .register(registry);
        Gauge.builder("app.simulation.base.latency", this, s -> s.baseLatencyMs)
                .description("Configured base service time per request")
                .baseUnit("milliseconds")
                .register(registry);
    }

    public <T> T run(Supplier<T> work) {
        rateEstimator.increment();
        queued.incrementAndGet();
        try {
            permits.acquire();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "Interrupted while queued");
        } finally {
            queued.decrementAndGet();
        }
        try {
            simulateServiceTime();
            return work.get();
        } finally {
            permits.release();
        }
    }

    private void simulateServiceTime() {
        int jitter = jitterMs;
        double sleep = baseLatencyMs
                + latencyPerRpsMs * rateEstimator.rate()
                + (jitter > 0 ? ThreadLocalRandom.current().nextInt(-jitter, jitter + 1) : 0);
        if (sleep < 1) {
            return;
        }
        try {
            Thread.sleep((long) sleep);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    public SimulationSettings current() {
        return new SimulationSettings(baseLatencyMs, latencyPerRpsMs, jitterMs, maxConcurrency,
                Math.round(rateEstimator.rate() * 10) / 10.0,
                maxConcurrency - permits.availablePermits(), queued.get());
    }

    public synchronized void update(Integer newBaseLatencyMs, Double newLatencyPerRpsMs, Integer newJitterMs) {
        if (newBaseLatencyMs != null) {
            baseLatencyMs = Math.max(0, newBaseLatencyMs);
        }
        if (newLatencyPerRpsMs != null) {
            latencyPerRpsMs = Math.max(0, newLatencyPerRpsMs);
        }
        if (newJitterMs != null) {
            jitterMs = Math.max(0, newJitterMs);
        }
    }

    public record SimulationSettings(int baseLatencyMs, double latencyPerRpsMs, int jitterMs,
                                     int maxConcurrency, double currentRequestRate,
                                     int busyWorkers, int queuedRequests) {
    }
}

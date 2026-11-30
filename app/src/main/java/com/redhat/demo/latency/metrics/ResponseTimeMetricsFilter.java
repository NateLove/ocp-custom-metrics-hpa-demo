package com.redhat.demo.latency.metrics;

import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.time.Duration;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.servlet.HandlerMapping;

/**
 * Publishes the custom metric that drives the HPA.
 *
 * <p>Micrometer timer {@value #RESPONSE_TIME_METRIC} is exposed on /actuator/prometheus as:
 * <ul>
 *   <li>{@code app_api_response_time_seconds_count} - number of requests</li>
 *   <li>{@code app_api_response_time_seconds_sum}   - total time spent</li>
 *   <li>{@code app_api_response_time_seconds_bucket} - SLO histogram buckets (for p95/p99)</li>
 *   <li>{@code app_api_response_time_seconds_max}   - max in the last window</li>
 * </ul>
 * Average response time per pod = rate(sum) / rate(count), which is what the autoscaler uses.
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class ResponseTimeMetricsFilter extends OncePerRequestFilter {

    public static final String RESPONSE_TIME_METRIC = "app.api.response.time";
    public static final String INFLIGHT_METRIC = "app.api.inflight.requests";

    private static final Duration[] SLO_BUCKETS = {
            Duration.ofMillis(25), Duration.ofMillis(50), Duration.ofMillis(75),
            Duration.ofMillis(100), Duration.ofMillis(150), Duration.ofMillis(200),
            Duration.ofMillis(300), Duration.ofMillis(500), Duration.ofMillis(750),
            Duration.ofSeconds(1), Duration.ofSeconds(2), Duration.ofSeconds(5),
            Duration.ofSeconds(10)
    };

    private final MeterRegistry registry;
    private final MetricsProperties props;
    private final AtomicInteger inflight;

    public ResponseTimeMetricsFilter(MeterRegistry registry, MetricsProperties props) {
        this.registry = registry;
        this.props = props;
        this.inflight = registry.gauge(INFLIGHT_METRIC, new AtomicInteger(0));
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        String path = request.getRequestURI();
        return !path.startsWith(props.pathPrefix()) || path.startsWith(props.excludedPrefix());
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {
        long start = System.nanoTime();
        inflight.incrementAndGet();
        boolean failed = false;
        try {
            chain.doFilter(request, response);
        } catch (IOException | ServletException | RuntimeException e) {
            failed = true;
            throw e;
        } finally {
            inflight.decrementAndGet();
            record(request, response, failed, System.nanoTime() - start);
        }
    }

    private void record(HttpServletRequest request, HttpServletResponse response, boolean failed, long nanos) {
        Object pattern = request.getAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE);
        String uri = pattern != null ? pattern.toString() : "UNKNOWN";
        int status = failed && response.getStatus() < 400 ? 500 : response.getStatus();

        Timer.builder(RESPONSE_TIME_METRIC)
                .description("Response time of REST API requests (custom metric used by the HPA)")
                .tag("method", request.getMethod())
                .tag("uri", uri)
                .tag("status", Integer.toString(status))
                .tag("outcome", outcome(status))
                .serviceLevelObjectives(SLO_BUCKETS)
                .register(registry)
                .record(nanos, TimeUnit.NANOSECONDS);
    }

    private static String outcome(int status) {
        if (status >= 500) return "SERVER_ERROR";
        if (status >= 400) return "CLIENT_ERROR";
        if (status >= 300) return "REDIRECTION";
        if (status >= 200) return "SUCCESS";
        return "INFORMATIONAL";
    }
}

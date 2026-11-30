package com.redhat.demo.latency.metrics;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.bind.DefaultValue;

@ConfigurationProperties(prefix = "demo.metrics")
public record MetricsProperties(
        @DefaultValue("/api/") String pathPrefix,
        @DefaultValue("/api/admin/") String excludedPrefix) {
}

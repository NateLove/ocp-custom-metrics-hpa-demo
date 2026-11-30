package com.redhat.demo.latency;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.redhat.demo.latency.metrics.ResponseTimeMetricsFilter;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import org.hamcrest.Matchers;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.actuate.observability.AutoConfigureObservability;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest(properties = {
        "demo.simulation.base-latency-ms=1",
        "demo.simulation.latency-per-rps-ms=0",
        "demo.simulation.jitter-ms=0"
})
@AutoConfigureMockMvc
@AutoConfigureObservability
class LatencyApiApplicationTests {

    @Autowired
    MockMvc mvc;

    @Autowired
    MeterRegistry registry;

    @Test
    void recordsCustomResponseTimeMetricWithUriTemplate() throws Exception {
        mvc.perform(get("/api/products/1")).andExpect(status().isOk());
        mvc.perform(get("/api/products/999999")).andExpect(status().isNotFound());

        Timer ok = registry.find(ResponseTimeMetricsFilter.RESPONSE_TIME_METRIC)
                .tags("uri", "/api/products/{id}", "status", "200").timer();
        Timer notFound = registry.find(ResponseTimeMetricsFilter.RESPONSE_TIME_METRIC)
                .tags("uri", "/api/products/{id}", "status", "404").timer();

        assertThat(ok).isNotNull();
        assertThat(ok.count()).isGreaterThanOrEqualTo(1);
        assertThat(notFound).isNotNull();
    }

    @Test
    void createsProducts() throws Exception {
        mvc.perform(post("/api/products")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"name\":\"widget\",\"category\":\"compute\",\"price\":1.50,\"stock\":3}"))
                .andExpect(status().isCreated());
    }

    @Test
    void adminEndpointIsNotRecorded() throws Exception {
        mvc.perform(get("/api/admin/simulation")).andExpect(status().isOk());
        assertThat(registry.find(ResponseTimeMetricsFilter.RESPONSE_TIME_METRIC)
                .tag("uri", "/api/admin/simulation").timer()).isNull();
    }

    @Test
    void exposesOpenApiSpecAndSwaggerUi() throws Exception {
        mvc.perform(get("/v3/api-docs"))
                .andExpect(status().isOk())
                .andExpect(content().string(Matchers.containsString("/api/products/{id}")))
                .andExpect(content().string(Matchers.not(Matchers.containsString("/actuator"))));
        mvc.perform(get("/swagger-ui/index.html")).andExpect(status().isOk());
    }

    @Test
    void exposesPrometheusEndpoint() throws Exception {
        mvc.perform(get("/api/products")).andExpect(status().isOk());
        mvc.perform(get("/actuator/prometheus"))
                .andExpect(status().isOk())
                .andExpect(content().string(Matchers.containsString("app_api_response_time_seconds_bucket")))
                .andExpect(content().string(Matchers.containsString("app_api_inflight_requests")));
    }
}

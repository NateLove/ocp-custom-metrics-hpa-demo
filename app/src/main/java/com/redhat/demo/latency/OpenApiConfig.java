package com.redhat.demo.latency;

import io.swagger.v3.oas.models.OpenAPI;
import io.swagger.v3.oas.models.info.Info;
import io.swagger.v3.oas.models.info.License;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class OpenApiConfig {

    @Bean
    OpenAPI latencyApiOpenApi() {
        return new OpenAPI().info(new Info()
                .title("Latency API")
                .version("1.0.0")
                .description("""
                        Demo REST API for custom-metric HPA on OpenShift.

                        Every `/api/**` call (except `/api/admin/**`) is timed into the custom metric \
                        `app_api_response_time_seconds`, which the HPA scales on. Calls made from this \
                        page count toward that metric too.

                        Simulated latency per pod = base + perRps x (req/s hitting the pod). \
                        Use the Simulation endpoints to change it at runtime.""")
                .license(new License().name("Apache 2.0")));
    }
}

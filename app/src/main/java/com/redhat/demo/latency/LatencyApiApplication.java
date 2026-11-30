package com.redhat.demo.latency;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

@SpringBootApplication
@ConfigurationPropertiesScan
public class LatencyApiApplication {

    public static void main(String[] args) {
        SpringApplication.run(LatencyApiApplication.class, args);
    }
}

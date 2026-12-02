package com.redhat.demo.latency.simulation;

import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Demo knob: change the simulated service time on a running pod without redeploying.
 * Not recorded in the custom metric (see demo.metrics.excluded-prefix).
 *
 * <pre>
 * curl -X PUT -H 'Content-Type: application/json' \
 *      -d '{"baseLatencyMs":300}' https://$ROUTE/api/admin/simulation
 * </pre>
 *
 * Note: this only affects the pod that receives the call.
 */
@RestController
@RequestMapping("/api/admin/simulation")
@Tag(name = "Simulation", description = "Inspect or change simulated latency on the pod that receives the call. Not recorded in the custom metric.")
public class SimulationAdminController {

    private final CapacitySimulator simulator;

    public SimulationAdminController(CapacitySimulator simulator) {
        this.simulator = simulator;
    }

    @Operation(summary = "Current simulation settings and live load for this pod")
    @GetMapping
    public CapacitySimulator.SimulationSettings get() {
        return simulator.current();
    }

    @Operation(summary = "Change simulated latency on this pod", description = "Omit a field to leave it unchanged, e.g. {\"baseLatencyMs\": 150}")
    @PutMapping
    public CapacitySimulator.SimulationSettings update(@RequestBody SimulationUpdate update) {
        simulator.update(update.baseLatencyMs(), update.latencyPerRpsMs(), update.jitterMs(), update.cpuWorkMs());
        return simulator.current();
    }

    public record SimulationUpdate(Integer baseLatencyMs, Double latencyPerRpsMs, Integer jitterMs, Double cpuWorkMs) {
    }
}

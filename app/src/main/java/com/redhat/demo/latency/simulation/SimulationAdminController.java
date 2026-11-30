package com.redhat.demo.latency.simulation;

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
public class SimulationAdminController {

    private final CapacitySimulator simulator;

    public SimulationAdminController(CapacitySimulator simulator) {
        this.simulator = simulator;
    }

    @GetMapping
    public CapacitySimulator.SimulationSettings get() {
        return simulator.current();
    }

    @PutMapping
    public CapacitySimulator.SimulationSettings update(@RequestBody SimulationUpdate update) {
        simulator.update(update.baseLatencyMs(), update.latencyPerRpsMs(), update.jitterMs());
        return simulator.current();
    }

    public record SimulationUpdate(Integer baseLatencyMs, Double latencyPerRpsMs, Integer jitterMs) {
    }
}

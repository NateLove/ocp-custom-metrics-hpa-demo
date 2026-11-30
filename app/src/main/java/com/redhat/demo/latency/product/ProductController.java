package com.redhat.demo.latency.product;

import com.redhat.demo.latency.simulation.CapacitySimulator;
import jakarta.validation.Valid;
import java.net.URI;
import java.util.List;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/products")
public class ProductController {

    private final ProductRepository repository;
    private final CapacitySimulator simulator;

    public ProductController(ProductRepository repository, CapacitySimulator simulator) {
        this.repository = repository;
        this.simulator = simulator;
    }

    @GetMapping
    public List<Product> list(@RequestParam(name = "q", required = false) String query,
                              @RequestParam(name = "limit", defaultValue = "50") int limit) {
        int safeLimit = Math.min(Math.max(limit, 1), 500);
        return simulator.run(() -> repository.findAll(query, safeLimit));
    }

    @GetMapping("/{id}")
    public Product get(@PathVariable long id) {
        return simulator.run(() -> repository.findById(id).orElseThrow(() -> notFound(id)));
    }

    @PostMapping
    public ResponseEntity<Product> create(@Valid @RequestBody ProductRequest request) {
        Product created = simulator.run(() -> repository.save(request));
        return ResponseEntity.created(URI.create("/api/products/" + created.id())).body(created);
    }

    @PutMapping("/{id}")
    public Product update(@PathVariable long id, @Valid @RequestBody ProductRequest request) {
        return simulator.run(() -> repository.update(id, request).orElseThrow(() -> notFound(id)));
    }

    @DeleteMapping("/{id}")
    public ResponseEntity<Void> delete(@PathVariable long id) {
        boolean removed = simulator.run(() -> repository.delete(id));
        if (!removed) {
            throw notFound(id);
        }
        return ResponseEntity.noContent().build();
    }

    private static ResponseStatusException notFound(long id) {
        return new ResponseStatusException(HttpStatus.NOT_FOUND, "Product " + id + " not found");
    }
}

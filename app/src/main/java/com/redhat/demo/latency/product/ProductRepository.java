package com.redhat.demo.latency.product;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.stereotype.Repository;

/** Simple in-memory store, pre-seeded with demo data. Each pod has its own copy. */
@Repository
public class ProductRepository {

    private static final String[] CATEGORIES = {"compute", "storage", "network", "security", "observability"};

    private final Map<Long, Product> products = new ConcurrentHashMap<>();
    private final AtomicLong ids = new AtomicLong();

    public ProductRepository() {
        for (int i = 1; i <= 25; i++) {
            String category = CATEGORIES[i % CATEGORIES.length];
            BigDecimal price = BigDecimal.valueOf(9.99 * i).setScale(2, RoundingMode.HALF_UP);
            save(new ProductRequest("%s-item-%02d".formatted(category, i), category, price, 10 * i));
        }
    }

    public List<Product> findAll(String query, int limit) {
        String q = query == null ? "" : query.toLowerCase(Locale.ROOT);
        return products.values().stream()
                .filter(p -> q.isEmpty()
                        || p.name().toLowerCase(Locale.ROOT).contains(q)
                        || p.category().toLowerCase(Locale.ROOT).contains(q))
                .sorted(Comparator.comparingLong(Product::id))
                .limit(limit)
                .toList();
    }

    public Optional<Product> findById(long id) {
        return Optional.ofNullable(products.get(id));
    }

    public Product save(ProductRequest req) {
        long id = ids.incrementAndGet();
        Product p = new Product(id, req.name(), req.category(), req.price(), req.stock());
        products.put(id, p);
        return p;
    }

    public Optional<Product> update(long id, ProductRequest req) {
        return Optional.ofNullable(products.computeIfPresent(id,
                (k, old) -> new Product(id, req.name(), req.category(), req.price(), req.stock())));
    }

    public boolean delete(long id) {
        return products.remove(id) != null;
    }
}

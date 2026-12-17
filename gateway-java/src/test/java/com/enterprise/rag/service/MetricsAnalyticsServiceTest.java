package com.enterprise.rag.service;

import com.enterprise.rag.model.RagMetric;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

class MetricsAnalyticsServiceTest {
    private final MetricsAnalyticsService analytics = new MetricsAnalyticsService();

    @Test
    void computesAccurateP50P95CacheHitAndRefusalRates() {
        List<RagMetric> records = new ArrayList<>();
        for (int i = 1; i <= 20; i++) {
            RagMetric m = new RagMetric();
            m.setTraceId("tr-" + i);
            m.setTotalMs(i * 10.0); // 10, 20, ..., 200
            m.setRecallMs(5.0);
            m.setRerankMs(15.0);
            m.setCacheHit(i <= 5);   // 5/20 = 0.25
            m.setRefused(i <= 2);    // 2/20 = 0.10
            m.setConfidenceScore(0.8);
            records.add(m);
        }

        Map<String, Object> summary = analytics.summarize(records);
        assertThat(summary.get("totalQueries")).isEqualTo(20);
        assertThat(summary.get("p50Ms")).isEqualTo(100.0);
        assertThat(summary.get("p95Ms")).isEqualTo(190.0);
        assertThat(summary.get("avgRecallRerankMs")).isEqualTo(20.0);
        assertThat(summary.get("cacheHitRate")).isEqualTo(0.25);
        assertThat(summary.get("refusalRate")).isEqualTo(0.1);
    }
}

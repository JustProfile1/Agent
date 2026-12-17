package com.enterprise.rag.service;

import com.enterprise.rag.model.RagMetric;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@Service
public class MetricsAnalyticsService {

    public Map<String, Object> summarize(List<RagMetric> records) {
        int total = records.size();
        if (total == 0) {
            Map<String, Object> empty = new LinkedHashMap<>();
            empty.put("totalQueries", 0);
            empty.put("p50Ms", 0.0);
            empty.put("p95Ms", 0.0);
            empty.put("avgRecallRerankMs", 0.0);
            empty.put("cacheHitRate", 0.0);
            empty.put("refusalRate", 0.0);
            empty.put("avgConfidence", 0.0);
            empty.put("recentTraces", List.of());
            return empty;
        }

        List<Double> totalLatencies = new ArrayList<>(total);
        double recallRerankSum = 0.0;
        double confidenceSum = 0.0;
        int cacheHits = 0;
        int refusals = 0;

        for (RagMetric m : records) {
            totalLatencies.add(m.getTotalMs());
            recallRerankSum += (m.getRecallMs() + m.getRerankMs());
            confidenceSum += m.getConfidenceScore();
            if (m.isCacheHit()) cacheHits++;
            if (m.isRefused()) refusals++;
        }

        totalLatencies.sort(Comparator.naturalOrder());

        List<Map<String, Object>> recentTraces = records.stream()
                .limit(20)
                .map(m -> {
                    Map<String, Object> row = new LinkedHashMap<>();
                    row.put("traceId", m.getTraceId());
                    row.put("questionPreview", m.getQuestionPreview());
                    row.put("cacheHit", m.isCacheHit());
                    row.put("recallMs", round2(m.getRecallMs()));
                    row.put("rerankMs", round2(m.getRerankMs()));
                    row.put("generationMs", round2(m.getGenerationMs()));
                    row.put("totalMs", round2(m.getTotalMs()));
                    row.put("denseCandidates", m.getDenseCandidates());
                    row.put("bm25Candidates", m.getBm25Candidates());
                    row.put("evidenceCount", m.getEvidenceCount());
                    row.put("confidenceScore", round4(m.getConfidenceScore()));
                    row.put("refused", m.isRefused());
                    row.put("indexVersion", m.getIndexVersion());
                    row.put("canaryRouted", m.isCanaryRouted());
                    row.put("createdAt", m.getCreatedAt());
                    return row;
                })
                .toList();

        Map<String, Object> summary = new LinkedHashMap<>();
        summary.put("totalQueries", total);
        summary.put("p50Ms", round2(percentile(totalLatencies, 50.0)));
        summary.put("p95Ms", round2(percentile(totalLatencies, 95.0)));
        summary.put("avgRecallRerankMs", round2(recallRerankSum / total));
        summary.put("cacheHitRate", round4((double) cacheHits / total));
        summary.put("refusalRate", round4((double) refusals / total));
        summary.put("avgConfidence", round4(confidenceSum / total));
        summary.put("recentTraces", recentTraces);
        return summary;
    }

    public double percentile(List<Double> sortedAsc, double p) {
        if (sortedAsc.isEmpty()) {
            return 0.0;
        }
        int idx = (int) Math.ceil((p / 100.0) * sortedAsc.size()) - 1;
        idx = Math.max(0, Math.min(sortedAsc.size() - 1, idx));
        return sortedAsc.get(idx);
    }

    private static double round2(double v) {
        return Math.round(v * 100.0) / 100.0;
    }

    private static double round4(double v) {
        return Math.round(v * 10000.0) / 10000.0;
    }
}

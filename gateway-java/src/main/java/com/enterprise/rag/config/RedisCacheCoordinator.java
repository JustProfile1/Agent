package com.enterprise.rag.config;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

import java.util.Set;

/**
 * Coordinates Redis semantic cache epoch invalidation from the Java Gateway
 * when tenant documents or ACL grants mutate. Safely degrades to no-op when
 * Redis is disabled in local/CI environments.
 */
@Component
public class RedisCacheCoordinator {
    private static final Logger log = LoggerFactory.getLogger(RedisCacheCoordinator.class);
    private static final String PREFIX = "rag:semcache";

    private final RagProperties properties;
    private final StringRedisTemplate redisTemplate;

    public RedisCacheCoordinator(RagProperties properties, ObjectProvider<StringRedisTemplate> redisProvider) {
        this.properties = properties;
        this.redisTemplate = redisProvider.getIfAvailable();
    }

    public void invalidateTenantCache(String tenantId) {
        if (!properties.getRedis().isEnabled() || redisTemplate == null) {
            return;
        }
        try {
            redisTemplate.opsForValue().increment(PREFIX + ":epoch:" + tenantId);
            Set<String> keys = redisTemplate.keys(PREFIX + ":" + tenantId + ":*");
            if (keys != null && !keys.isEmpty()) {
                redisTemplate.delete(keys);
            }
        } catch (Exception ex) {
            log.warn("Redis cache invalidation skipped for tenant {}: {}", tenantId, ex.getMessage());
        }
    }
}

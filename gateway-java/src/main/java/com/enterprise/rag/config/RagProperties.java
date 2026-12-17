package com.enterprise.rag.config;

import lombok.Getter;
import lombok.Setter;
import org.springframework.boot.context.properties.ConfigurationProperties;

@Getter
@Setter
@ConfigurationProperties(prefix = "app")
public class RagProperties {
    private Rag rag = new Rag();
    private Security security = new Security();
    private Storage storage = new Storage();
    private Redis redis = new Redis();

    @Getter
    @Setter
    public static class Rag {
        private String apiUrl = "http://127.0.0.1:8765";
        private String internalKey = "local-rag-development-key-change-me";
        private int connectTimeoutMs = 3000;
        private int readTimeoutMs = 30000;
    }

    @Getter
    @Setter
    public static class Security {
        private String jwtSecret = "local-dev-jwt-secret-change-this-to-32-plus-chars";
        private long tokenHours = 8;
        private String defaultTenant = "default";
    }

    @Getter
    @Setter
    public static class Storage {
        private String documentRoot = "./.data/documents";
        private long maxUploadBytes = 52428800L;
    }

    @Getter
    @Setter
    public static class Redis {
        private boolean enabled = false;
    }
}

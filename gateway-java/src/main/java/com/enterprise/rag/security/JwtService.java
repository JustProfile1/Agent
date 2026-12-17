package com.enterprise.rag.security;

import com.enterprise.rag.config.RagProperties;
import com.enterprise.rag.model.AppUser;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.stereotype.Service;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;

@Service
public class JwtService {
    private static final Base64.Encoder ENCODER = Base64.getUrlEncoder().withoutPadding();
    private static final Base64.Decoder DECODER = Base64.getUrlDecoder();

    private final ObjectMapper mapper;
    private final byte[] secret;
    private final long tokenHours;

    public JwtService(ObjectMapper mapper, RagProperties properties) {
        this.mapper = mapper;
        this.secret = properties.getSecurity().getJwtSecret().getBytes(StandardCharsets.UTF_8);
        this.tokenHours = properties.getSecurity().getTokenHours();
    }

    public String issue(AppUser user) {
        try {
            String header = ENCODER.encodeToString(
                    mapper.writeValueAsBytes(Map.of("alg", "HS256", "typ", "JWT"))
            );
            long now = Instant.now().getEpochSecond();
            Map<String, Object> claims = new LinkedHashMap<>();
            claims.put("sub", user.getUsername());
            claims.put("uid", user.getId());
            claims.put("role", user.getRole().name());
            claims.put("tenant", user.getTenantId());
            claims.put("platform_admin", user.isPlatformAdmin());
            claims.put("iat", now);
            claims.put("exp", now + tokenHours * 3600L);

            String payload = ENCODER.encodeToString(mapper.writeValueAsBytes(claims));
            String unsigned = header + "." + payload;
            return unsigned + "." + ENCODER.encodeToString(sign(unsigned));
        } catch (Exception ex) {
            throw new IllegalStateException("Failed to sign JWT token", ex);
        }
    }

    public Map<String, Object> verify(String token) {
        try {
            String[] parts = token.split("\\.");
            if (parts.length != 3) {
                return null;
            }
            String unsigned = parts[0] + "." + parts[1];
            byte[] expectedSig = sign(unsigned);
            byte[] providedSig = DECODER.decode(parts[2]);
            if (!MessageDigest.isEqual(expectedSig, providedSig)) {
                return null;
            }
            String alg = mapper.readTree(DECODER.decode(parts[0])).path("alg").asText();
            if (!"HS256".equals(alg)) {
                return null;
            }
            Map<String, Object> claims = mapper.readValue(
                    DECODER.decode(parts[1]), new TypeReference<>() {}
            );
            Object exp = claims.get("exp");
            if (!(exp instanceof Number n) || n.longValue() <= Instant.now().getEpochSecond()) {
                return null;
            }
            return claims;
        } catch (Exception ex) {
            return null;
        }
    }

    private byte[] sign(String unsigned) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(secret, "HmacSHA256"));
        return mac.doFinal(unsigned.getBytes(StandardCharsets.UTF_8));
    }
}

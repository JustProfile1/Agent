package com.enterprise.rag.controller;

import com.enterprise.rag.config.RagProperties;
import com.enterprise.rag.dto.AuthDtos;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.Tenant;
import com.enterprise.rag.model.UserRole;
import com.enterprise.rag.repository.AppUserRepository;
import com.enterprise.rag.repository.TenantRepository;
import com.enterprise.rag.security.JwtService;
import jakarta.validation.Valid;
import org.springframework.http.HttpStatus;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

import java.util.LinkedHashMap;
import java.util.Map;

@RestController
@RequestMapping("/api/auth")
public class AuthController {
    private final AppUserRepository users;
    private final TenantRepository tenants;
    private final PasswordEncoder passwordEncoder;
    private final JwtService jwtService;
    private final RagProperties properties;

    public AuthController(
            AppUserRepository users,
            TenantRepository tenants,
            PasswordEncoder passwordEncoder,
            JwtService jwtService,
            RagProperties properties
    ) {
        this.users = users;
        this.tenants = tenants;
        this.passwordEncoder = passwordEncoder;
        this.jwtService = jwtService;
        this.properties = properties;
    }

    /**
     * One-time initial platform bootstrap: creates the default tenant and initial platform ADMIN
     * only when zero users exist in the database.
     */
    @PostMapping("/bootstrap")
    public Map<String, Object> bootstrap(@Valid @RequestBody AuthDtos.BootstrapRequest req) {
        if (users.count() > 0) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "System already bootstrapped");
        }
        String tenantId = (req.tenantId() != null && !req.tenantId().isBlank())
                ? req.tenantId().trim()
                : properties.getSecurity().getDefaultTenant();
        String tenantName = (req.tenantName() != null && !req.tenantName().isBlank())
                ? req.tenantName().trim()
                : "Default Enterprise Tenant";

        Tenant tenant = new Tenant();
        tenant.setId(tenantId);
        tenant.setDisplayName(tenantName);
        tenants.save(tenant);

        AppUser admin = new AppUser();
        admin.setUsername(req.username().trim());
        admin.setDisplayName(req.displayName().trim());
        admin.setPasswordHash(passwordEncoder.encode(req.password()));
        admin.setRole(UserRole.ADMIN);
        admin.setTenantId(tenantId);
        admin.setPlatformAdmin(true);
        AppUser saved = users.save(admin);

        return authResponse(saved);
    }

    @PostMapping("/login")
    public Map<String, Object> login(@Valid @RequestBody AuthDtos.LoginRequest req) {
        AppUser user = users.findByUsername(req.username().trim())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.UNAUTHORIZED, "Invalid username or password"));
        if (!user.isEnabled() || !passwordEncoder.matches(req.password(), user.getPasswordHash())) {
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "Invalid username or password");
        }
        return authResponse(user);
    }

    @GetMapping("/me")
    public Map<String, Object> me(@AuthenticationPrincipal AppUser user) {
        return userProfile(user);
    }

    private Map<String, Object> authResponse(AppUser user) {
        Map<String, Object> res = new LinkedHashMap<>();
        res.put("token", jwtService.issue(user));
        res.put("user", userProfile(user));
        return res;
    }

    private static Map<String, Object> userProfile(AppUser user) {
        Map<String, Object> profile = new LinkedHashMap<>();
        profile.put("id", user.getId());
        profile.put("username", user.getUsername());
        profile.put("displayName", user.getDisplayName());
        profile.put("role", user.getRole().name());
        profile.put("tenantId", user.getTenantId());
        profile.put("platformAdmin", user.isPlatformAdmin());
        return profile;
    }
}

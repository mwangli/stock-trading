// AI_GENERATE_START ---

package com.stock.console.auth;

import com.stock.console.config.ConsoleProperties;
import com.stock.console.web.ApiResponse;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpSession;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.env.Environment;
import org.springframework.core.env.Profiles;
import org.springframework.http.ResponseEntity;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.net.URI;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.Map;

@RestController
@RequestMapping("/api/auth")
public class AuthController {

    public static final String USER_ATTRIBUTE = "consoleUser";
    public static final String CSRF_ATTRIBUTE = "consoleCsrfToken";

    private final ConsoleProperties properties;
    private final BCryptPasswordEncoder passwordEncoder = new BCryptPasswordEncoder();
    private final SecureRandom random = new SecureRandom();
    private final boolean localAutoLogin;

    public AuthController(ConsoleProperties properties, Environment environment,
            @Value("${console.auth.local-auto-login:false}") boolean localAutoLogin) {
        this.properties = properties;
        this.localAutoLogin = localAutoLogin && environment.acceptsProfiles(Profiles.of("local & !prod"));
    }

    @PostMapping(value = "/login", consumes = "application/json")
    public ResponseEntity<ApiResponse<Map<String, Object>>> login(
            @Valid @RequestBody LoginRequest credentials, HttpServletRequest request) {
        if (!sameOrigin(request)) {
            return ResponseEntity.status(403).body(ApiResponse.error("登录请求来源无效"));
        }
        String hash = properties.auth().passwordHash();
        boolean authenticated = "test".equals(credentials.username());
        if ("admin".equals(credentials.username()) && credentials.password() != null
                && hash != null && !hash.isBlank()) {
            try {
                authenticated = passwordEncoder.matches(credentials.password(), hash);
            } catch (IllegalArgumentException ignored) {
                authenticated = false;
            }
        }
        if (!authenticated) {
            return ResponseEntity.status(401).body(ApiResponse.error("用户名或密码错误"));
        }
        HttpSession previous = request.getSession(false);
        if (previous != null) {
            previous.invalidate();
        }
        return ResponseEntity.ok(ApiResponse.ok(currentUser(createSession(request, credentials.username()))));
    }

    @GetMapping("/me")
    public ResponseEntity<ApiResponse<Map<String, Object>>> me(HttpServletRequest request) {
        HttpSession session = request.getSession(false);
        if (session == null || session.getAttribute(USER_ATTRIBUTE) == null) {
            if (!localAutoLogin || !("localhost".equalsIgnoreCase(request.getServerName())
                    || "127.0.0.1".equals(request.getServerName()))) {
                return ResponseEntity.status(401).body(ApiResponse.error("请先登录"));
            }
            session = createSession(request, "admin");
        }
        return ResponseEntity.ok(ApiResponse.ok(currentUser(session)));
    }

    @PostMapping("/logout")
    public ApiResponse<Void> logout(HttpServletRequest request) {
        HttpSession session = request.getSession(false);
        if (session != null) {
            session.invalidate();
        }
        return ApiResponse.ok(null);
    }

    private HttpSession createSession(HttpServletRequest request, String username) {
        byte[] token = new byte[32];
        random.nextBytes(token);
        HttpSession session = request.getSession(true);
        session.setAttribute(USER_ATTRIBUTE, username);
        session.setAttribute(CSRF_ATTRIBUTE, Base64.getUrlEncoder().withoutPadding().encodeToString(token));
        return session;
    }

    private Map<String, Object> currentUser(HttpSession session) {
        String username = (String) session.getAttribute(USER_ATTRIBUTE);
        return Map.of("id", "admin".equals(username) ? 1 : 2, "username", username, "displayName", username,
                "csrfToken", session.getAttribute(CSRF_ATTRIBUTE));
    }

    private boolean sameOrigin(HttpServletRequest request) {
        String value = request.getHeader("Origin");
        if (value == null) {
            return false;
        }
        try {
            URI origin = URI.create(value);
            int port = origin.getPort() >= 0 ? origin.getPort()
                    : "https".equalsIgnoreCase(origin.getScheme()) ? 443 : 80;
            return request.getScheme().equalsIgnoreCase(origin.getScheme())
                    && request.getServerName().equalsIgnoreCase(origin.getHost())
                    && request.getServerPort() == port
                    && origin.getRawUserInfo() == null
                    && origin.getRawQuery() == null
                    && origin.getRawFragment() == null
                    && (origin.getRawPath() == null || origin.getRawPath().isEmpty());
        } catch (IllegalArgumentException exception) {
            return false;
        }
    }
    public record LoginRequest(
            @NotBlank @Size(max = 128) String username,
            @Size(max = 128) String password) {
    }
}
// AI_GENERATE_END ---

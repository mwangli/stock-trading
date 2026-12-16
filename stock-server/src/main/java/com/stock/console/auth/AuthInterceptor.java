// AI_GENERATE_START --

package com.stock.console.auth;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stock.console.web.ApiResponse;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpSession;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Set;

@Component
public class AuthInterceptor implements HandlerInterceptor {

    private static final Set<String> READ_METHODS = Set.of("GET", "HEAD", "OPTIONS");
    private final ObjectMapper objectMapper;

    public AuthInterceptor(ObjectMapper objectMapper) {
        this.objectMapper = objectMapper;
    }

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler)
            throws IOException {
        HttpSession session = request.getSession(false);
        if (session == null || session.getAttribute(AuthController.USER_ATTRIBUTE) == null) {
            return reject(response, 401, "请先登录");
        }
        if (!READ_METHODS.contains(request.getMethod())) {
            if (!"admin".equals(session.getAttribute(AuthController.USER_ATTRIBUTE))
                    && !"/api/auth/logout".equals(request.getRequestURI())) {
                return reject(response, 403, "没有操作权限");
            }
            String expected = (String) session.getAttribute(AuthController.CSRF_ATTRIBUTE);
            String supplied = request.getHeader("X-CSRF-Token");
            if (expected == null || supplied == null || !MessageDigest.isEqual(
                    expected.getBytes(StandardCharsets.UTF_8), supplied.getBytes(StandardCharsets.UTF_8))) {
                return reject(response, 403, "请求校验失败，请刷新登录状态");
            }
        }
        return true;
    }

    private boolean reject(HttpServletResponse response, int status, String message) throws IOException {
        response.setStatus(status);
        response.setContentType("application/json");
        response.setCharacterEncoding(StandardCharsets.UTF_8.name());
        objectMapper.writeValue(response.getWriter(), ApiResponse.error(message));
        return false;
    }
}
// AI_GENERATE_END --

// AI_GENERATE_START -

package com.stock.console.command;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stock.console.web.ApiResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Map;
import java.util.UUID;

@Service
public class CoreCommandService {

    private static final long MAX_UPLOAD_BYTES = 512L * 1024 * 1024;
    private final ObjectMapper objectMapper;
    private final HttpClient httpClient;
    private final URI baseUri;
    private final String token;
    private final Duration timeout;
    private final Duration uploadTimeout;

    public CoreCommandService(
            ObjectMapper objectMapper,
            @Value("${console.core.url}") String url,
            @Value("${console.core.token}") String token,
            @Value("${console.core.timeout-seconds}") long timeoutSeconds,
            @Value("${console.core.upload-timeout-seconds}") long uploadTimeoutSeconds) {
        this.objectMapper = objectMapper;
        this.baseUri = URI.create(url);
        if ((!"http".equals(baseUri.getScheme()) && !"https".equals(baseUri.getScheme()))
                || baseUri.getHost() == null || baseUri.getUserInfo() != null
                || baseUri.getQuery() != null || baseUri.getFragment() != null
                || (!baseUri.getPath().isEmpty() && !"/".equals(baseUri.getPath()))) {
            throw new IllegalArgumentException("Python 核心地址必须是 HTTP 服务源地址");
        }
        this.token = token;
        this.timeout = Duration.ofSeconds(timeoutSeconds);
        this.uploadTimeout = Duration.ofSeconds(uploadTimeoutSeconds);
        this.httpClient = HttpClient.newBuilder()
                .connectTimeout(Duration.ofSeconds(10))
                .followRedirects(HttpClient.Redirect.NEVER)
                .build();
    }

    public ResponseEntity<ApiResponse<JsonNode>> modelArtifactStatus() {
        return get("/internal/model/artifact-status");
    }

    public ResponseEntity<ApiResponse<JsonNode>> catalog() {
        return get("/internal/command/catalog");
    }

    public ResponseEntity<ApiResponse<JsonNode>> submit(
            UUID requestId, String action, Map<String, Object> parameters, String requestedBy) {
        try {
            String payload = objectMapper.writeValueAsString(Map.of(
                    "requestId", requestId.toString(), "action", action,
                    "parameters", parameters, "source", "WEB", "requestedBy", requestedBy));
            return send(request("/internal/command/submit", timeout)
                    .header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString(payload, StandardCharsets.UTF_8))
                    .build(), true);
        } catch (IOException exception) {
            return ResponseEntity.badRequest().body(ApiResponse.error("命令参数无法编码"));
        }
    }

    public ResponseEntity<ApiResponse<JsonNode>> list(int limit) {
        if (limit < 1 || limit > 200) {
            throw new IllegalArgumentException("任务数量必须介于 1 和 200 之间");
        }
        return get("/internal/commandRun/list?limit=" + limit);
    }

    public ResponseEntity<ApiResponse<JsonNode>> byRequestId(UUID requestId) {
        return get("/internal/commandRun/byRequestId/" + requestId);
    }

    public ResponseEntity<ApiResponse<JsonNode>> detail(UUID runId) {
        return get("/internal/commandRun/" + runId);
    }

    public ResponseEntity<ApiResponse<JsonNode>> logs(UUID runId) {
        return get("/internal/commandRun/" + runId + "/logs");
    }

    public ResponseEntity<ApiResponse<JsonNode>> researchList(String keyword, int limit, int offset) {
        if (limit < 1 || limit > 200 || offset < 0) {
            throw new IllegalArgumentException("研究记录分页参数无效");
        }
        if (keyword.length() > 256) {
            throw new IllegalArgumentException("研究检索关键词不能超过 256 个字符");
        }
        return get("/internal/research/list?keyword=" + URLEncoder.encode(keyword, StandardCharsets.UTF_8)
                + "&limit=" + limit + "&offset=" + offset);
    }

    public ResponseEntity<ApiResponse<JsonNode>> researchDetail(String researchId) {
        if (!researchId.matches("[A-Za-z0-9_-]{1,128}")) {
            throw new IllegalArgumentException("研究记录 ID 无效");
        }
        return get("/internal/research/" + URLEncoder.encode(researchId, StandardCharsets.UTF_8));
    }

    public ResponseEntity<ApiResponse<JsonNode>> importResearch(JsonNode payload) {
        if (!payload.isObject() || !payload.path("records").isArray() || payload.path("records").isEmpty()) {
            throw new IllegalArgumentException("研究记录必须是非空数组");
        }
        try {
            byte[] body = objectMapper.writeValueAsBytes(payload);
            if (body.length > 1_048_576) {
                return ResponseEntity.status(413).body(ApiResponse.error("研究记录请求不能超过 1 MiB"));
            }
            return send(request("/internal/research/import", timeout)
                    .header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofByteArray(body))
                    .build(), true);
        } catch (IOException exception) {
            return ResponseEntity.badRequest().body(ApiResponse.error("研究记录无法编码"));
        }
    }

    public ResponseEntity<ApiResponse<JsonNode>> upload(MultipartFile file) {
        if (file.isEmpty()) {
            throw new IllegalArgumentException("模型包不能为空");
        }
        if (file.getSize() > MAX_UPLOAD_BYTES) {
            return ResponseEntity.status(413).body(ApiResponse.error("模型包不能超过 512 MiB"));
        }
        try (InputStream input = file.getInputStream()) {
            HttpRequest.BodyPublisher publisher = HttpRequest.BodyPublishers.fromPublisher(
                    HttpRequest.BodyPublishers.ofInputStream(() -> input), file.getSize());
            return send(request("/internal/modelPackage/upload", uploadTimeout)
                    .header("Content-Type", "application/zip")
                    .POST(publisher).build(), true);
        } catch (IOException exception) {
            return ResponseEntity.status(503).body(ApiResponse.error("无法读取模型上传内容"));
        }
    }

    private ResponseEntity<ApiResponse<JsonNode>> get(String path) {
        return send(request(path, timeout).GET().build(), false);
    }

    private HttpRequest.Builder request(String path, Duration requestTimeout) {
        if (token == null || token.isBlank()) {
            throw new IllegalStateException("未配置 Python 核心调用凭据");
        }
        return HttpRequest.newBuilder(baseUri.resolve(path))
                .timeout(requestTimeout)
                .header("Accept", "application/json")
                .header("Authorization", "Bearer " + token);
    }

    private ResponseEntity<ApiResponse<JsonNode>> send(HttpRequest request, boolean mutation) {
        try {
            HttpResponse<String> response = httpClient.send(request,
                    HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
            JsonNode result;
            try {
                result = objectMapper.readTree(response.body());
            } catch (IOException exception) {
                return ResponseEntity.status(503).body(ApiResponse.error("Python 核心返回了无法解析的结果"));
            }
            if (result == null) {
                return ResponseEntity.status(503).body(ApiResponse.error("Python 核心未返回结果"));
            }
            if (response.statusCode() >= 200 && response.statusCode() < 300) {
                return ResponseEntity.status(response.statusCode()).body(ApiResponse.ok(result));
            }
            String message = result.path("message").asText("Python 核心拒绝了请求");
            return ResponseEntity.status(response.statusCode()).body(ApiResponse.error(message));
        } catch (IOException exception) {
            return unavailable(mutation);
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            return unavailable(mutation);
        }
    }

    private ResponseEntity<ApiResponse<JsonNode>> unavailable(boolean mutation) {
        return ResponseEntity.status(503).body(ApiResponse.error(mutation
                ? "调用结果尚不确定；请先查询结果，再使用原始请求重新提交，勿重复执行"
                : "暂时无法读取 Python 核心状态"));
    }
}
// AI_GENERATE_END -

// AI_GENERATE_START -

package com.stock.console.command;

import com.fasterxml.jackson.databind.JsonNode;
import com.stock.console.auth.AuthController;
import com.stock.console.web.ApiResponse;
import jakarta.servlet.http.HttpSession;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.util.Map;
import java.util.UUID;

@RestController
@RequestMapping("/api")
public class CommandController {

    private final CoreCommandService core;

    public CommandController(CoreCommandService core) {
        this.core = core;
    }

    @GetMapping("/models/artifact-status")
    public ResponseEntity<ApiResponse<JsonNode>> modelArtifactStatus() {
        return core.modelArtifactStatus();
    }

    @GetMapping("/command/catalog")
    public ResponseEntity<ApiResponse<JsonNode>> catalog() {
        return core.catalog();
    }

    @PostMapping(value = "/command/submit", consumes = "application/json")
    public ResponseEntity<ApiResponse<JsonNode>> submit(
            @Valid @RequestBody CommandRequest command, HttpSession session) {
        return core.submit(command.requestId(), command.action(), command.parameters(),
                (String) session.getAttribute(AuthController.USER_ATTRIBUTE));
    }

    @GetMapping("/commandRun/list")
    public ResponseEntity<ApiResponse<JsonNode>> list(@RequestParam(defaultValue = "50") int limit) {
        return core.list(limit);
    }

    @GetMapping("/commandRun/byRequestId/{requestId}")
    public ResponseEntity<ApiResponse<JsonNode>> byRequestId(@PathVariable UUID requestId) {
        return core.byRequestId(requestId);
    }

    @GetMapping("/commandRun/{runId}")
    public ResponseEntity<ApiResponse<JsonNode>> detail(@PathVariable UUID runId) {
        return core.detail(runId);
    }

    @GetMapping("/commandRun/{runId}/logs")
    public ResponseEntity<ApiResponse<JsonNode>> logs(@PathVariable UUID runId) {
        return core.logs(runId);
    }

    @GetMapping("/research/list")
    public ResponseEntity<ApiResponse<JsonNode>> researchList(
            @RequestParam(defaultValue = "") String keyword,
            @RequestParam(defaultValue = "50") int limit,
            @RequestParam(defaultValue = "0") int offset) {
        return core.researchList(keyword, limit, offset);
    }

    @GetMapping("/research/{researchId}")
    public ResponseEntity<ApiResponse<JsonNode>> researchDetail(@PathVariable String researchId) {
        return core.researchDetail(researchId);
    }

    @PostMapping(value = "/research/import", consumes = "application/json")
    public ResponseEntity<ApiResponse<JsonNode>> importResearch(@RequestBody JsonNode request) {
        return core.importResearch(request);
    }

    @PostMapping(value = "/modelPackage/upload", consumes = "multipart/form-data")
    public ResponseEntity<ApiResponse<JsonNode>> upload(@RequestParam("file") MultipartFile file) {
        return core.upload(file);
    }

    public record CommandRequest(
            @NotNull UUID requestId,
            @NotNull @Pattern(regexp = "[a-z][a-z0-9-]{0,63}") String action,
            @NotNull Map<String, Object> parameters) {
    }
}
// AI_GENERATE_END -

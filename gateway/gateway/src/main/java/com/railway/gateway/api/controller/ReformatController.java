package com.railway.gateway.api.controller;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.io.IOException;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/v1/reformat")
public class ReformatController {
    // Only structural attributes can reach the model. Never accept document text or a prompt.
    public record Style(@NotNull @Pattern(regexp="body|heading|title|list|cell|header|caption") String role,
                        @Min(0) @Max(9) int level, int size, int alignment,
                        boolean bold, boolean italic, boolean uppercase, int count,
                        int averageLength, int firstPosition) {}
    public record Profiles(@NotEmpty @Size(max=48) List<@NotNull @Valid Style> source,
                           @NotEmpty @Size(max=48) List<@NotNull @Valid Style> sample) {}

    private final HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(8)).build();
    private final ObjectMapper json;
    private final URI endpoint;
    private final String key;
    private final String model;

    public ReformatController(ObjectMapper json, @Value("${AI_API_URL:http://localhost:11435/v1}") String url,
                              @Value("${AI_API_KEY:sk-local-key}") String key,
                              @Value("${QWEN_MODEL_NAME:muse-spark-1.3}") String model) {
        this.json = json;
        this.endpoint = URI.create(url.replaceAll("/+$", "") + "/chat/completions");
        this.key = key;
        this.model = model;
    }

    @PostMapping("/styles")
    public ResponseEntity<?> match(@Valid @RequestBody Profiles profiles) {
        String prompt = """
            Match each source paragraph style to the corresponding sample style by function.
            Prefer same role, heading level, relative size, emphasis, frequency and position.
            Role is a heuristic. Short bold or centered body styles may represent headings.
            Match table cells only to table cells (header or cell). Use -1 for no counterpart.
            Return ONLY JSON {"matches":[0,1,-1]} with one zero-based sample index per
            source entry in source order. Reuse indices as necessary.
            """;
        try {
            var payload = Map.of("model", model, "messages", List.of(
                    Map.of("role", "system", "content", prompt),
                    Map.of("role", "user", "content", json.writeValueAsString(profiles))));
            var request = HttpRequest.newBuilder(endpoint).timeout(Duration.ofSeconds(90))
                    .header("Content-Type", "application/json").header("Authorization", "Bearer " + key)
                    .POST(HttpRequest.BodyPublishers.ofString(json.writeValueAsString(payload))).build();
            var response = client.send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() == 200) {
                String answer = json.readTree(response.body()).at("/choices/0/message/content").asText().strip()
                        .replaceFirst("^```(?:json)?", "").replaceFirst("```$", "");
                JsonNode matches = json.readTree(answer).path("matches");
                if (matches.isArray() && matches.size() == profiles.source().size()) {
                    for (var index : matches) {
                        if (!index.isInt() || index.intValue() < -1 || index.intValue() >= profiles.sample().size()) {
                            return invalidResponse();
                        }
                    }
                    return ResponseEntity.ok(Map.of("matches", matches));
                }
                return invalidResponse();
            }
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        } catch (IOException ex) {
            return invalidResponse();
        }
        return ResponseEntity.status(502).body(Map.of("message", "ИИ недоступен. Проверьте подключение к модели."));
    }

    private ResponseEntity<?> invalidResponse() {
        return ResponseEntity.status(502).body(Map.of("message", "Не удалось получить соответствие стилей от ИИ. Повторите попытку."));
    }
}

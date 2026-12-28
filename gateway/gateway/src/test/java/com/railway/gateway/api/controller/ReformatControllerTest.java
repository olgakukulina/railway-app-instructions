package com.railway.gateway.api.controller;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;

class ReformatControllerTest {
    @Test
    void acceptsOnlyACompleteMappingIntoTheSample() throws Exception {
        var json = new ObjectMapper();
        var answer = new AtomicReference<>("{\"matches\":[0]}");
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/chat/completions", exchange -> {
            exchange.getRequestBody().readAllBytes();
            byte[] data = json.writeValueAsBytes(Map.of("choices", List.of(
                    Map.of("message", Map.of("content", answer.get())))));
            exchange.sendResponseHeaders(200, data.length);
            exchange.getResponseBody().write(data);
            exchange.close();
        });
        server.start();
        try {
            var controller = new ReformatController(json, "http://127.0.0.1:" + server.getAddress().getPort() + "/v1/", "test", "model");
            var styles = List.of(new ReformatController.Style("body", 0, 24, 0, false, false, false, 1, 15, 0));
            var request = new ReformatController.Profiles(styles, styles);
            assertEquals(200, controller.match(request).getStatusCode().value());
            for (String invalid : List.of("{\"matches\":[1]}", "{\"matches\":[]}", "{\"matches\":[\"text\"]}", "invalid")) {
                answer.set(invalid);
                assertEquals(502, controller.match(request).getStatusCode().value());
            }
        } finally {
            server.stop(0);
        }
    }
}

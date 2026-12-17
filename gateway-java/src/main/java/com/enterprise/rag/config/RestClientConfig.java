package com.enterprise.rag.config;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.client.RestClient;

@Configuration
public class RestClientConfig {

    @Bean
    public RestClient ragRestClient(RagProperties properties) {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(properties.getRag().getConnectTimeoutMs());
        factory.setReadTimeout(properties.getRag().getReadTimeoutMs());
        return RestClient.builder()
                .baseUrl(properties.getRag().getApiUrl())
                .requestFactory(factory)
                .build();
    }
}

package com.agenthub.common.config;

import org.springframework.boot.ApplicationArguments;
import org.springframework.boot.ApplicationRunner;
import org.springframework.core.env.Environment;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Component;

import java.util.Arrays;

@Component
public class ProductionAccountValidator implements ApplicationRunner {
    private final Environment environment;
    private final JdbcTemplate jdbc;
    private final PasswordEncoder passwords;

    public ProductionAccountValidator(Environment environment, JdbcTemplate jdbc, PasswordEncoder passwords) {
        this.environment = environment;
        this.jdbc = jdbc;
        this.passwords = passwords;
    }

    @Override
    public void run(ApplicationArguments args) {
        boolean production = Arrays.stream(environment.getActiveProfiles())
                .anyMatch(profile -> profile.equalsIgnoreCase("prod") || profile.equalsIgnoreCase("production"));
        if (!production) return;
        for (String hash : jdbc.queryForList("SELECT password_hash FROM sys_user WHERE status='active'", String.class)) {
            if (passwords.matches("admin123", hash)) {
                throw new IllegalStateException("Unsafe production account configuration. Rotate or disable accounts using the default password before production startup.");
            }
        }
    }
}

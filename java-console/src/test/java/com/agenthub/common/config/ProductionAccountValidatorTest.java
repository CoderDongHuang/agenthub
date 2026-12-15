package com.agenthub.common.config;

import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class ProductionAccountValidatorTest {
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final BCryptPasswordEncoder passwords = new BCryptPasswordEncoder();

    @Test void developmentDoesNotQueryAccounts() {
        new ProductionAccountValidator(new MockEnvironment(), jdbc, passwords).run(null);
        verifyNoInteractions(jdbc);
    }

    @Test void productionAndMixedProfilesRejectDefaultPasswords() {
        when(jdbc.queryForList(anyString(), eq(String.class))).thenReturn(List.of(passwords.encode("admin123")));
        for (String[] profiles : new String[][] {{"prod"}, {"production"}, {"dev", "PROD"}}) {
            MockEnvironment environment = new MockEnvironment();
            environment.setActiveProfiles(profiles);
            assertThrows(IllegalStateException.class, () -> new ProductionAccountValidator(environment, jdbc, passwords).run(null));
        }
    }

    @Test void productionAcceptsRotatedOrDisabledAccounts() {
        MockEnvironment environment = new MockEnvironment();
        environment.setActiveProfiles("prod");
        when(jdbc.queryForList("SELECT password_hash FROM sys_user WHERE status='active'", String.class))
                .thenReturn(List.of(passwords.encode("a-different-local-test-password")), List.of());
        ProductionAccountValidator validator = new ProductionAccountValidator(environment, jdbc, passwords);
        assertDoesNotThrow(() -> validator.run(null));
        assertDoesNotThrow(() -> validator.run(null));
    }
}

-- Runs only on first initialization of an empty pgdata volume.
-- POSTGRES_DB already creates "helpdesk"; add the test database.

CREATE DATABASE helpdesk_test OWNER helpdesk;

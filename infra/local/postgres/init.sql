SELECT 'CREATE DATABASE ngos OWNER ' || quote_ident(current_user)
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'ngos')
\gexec

SELECT 'CREATE DATABASE donations OWNER ' || quote_ident(current_user)
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'donations')
\gexec

\connect ngos
\i /docker-init/ngo-init.sql

\connect donations
\i /docker-init/donation-init.sql

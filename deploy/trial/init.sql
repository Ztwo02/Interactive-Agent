-- Only mounted by the disposable local test stack.
CREATE DATABASE IF NOT EXISTS ia_platform_test CHARACTER SET utf8mb4;
GRANT ALL PRIVILEGES ON ia_platform_test.* TO 'ia'@'%';

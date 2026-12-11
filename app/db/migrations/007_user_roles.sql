-- 007_user_roles.sql — assignable operator roles.
--
-- Telegram IDs listed in the ADMIN_IDS environment variable are always admins
-- (the bootstrap super-admins and cannot be demoted). This column lets an admin
-- grant the same console access to other users from the admin panel.
ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'player'
    CHECK (role IN ('admin', 'player'));

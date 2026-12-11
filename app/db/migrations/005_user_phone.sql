-- Add phone_number to users for Telegram contact-sharing registration.
ALTER TABLE users ADD COLUMN IF NOT EXISTS phone_number TEXT;

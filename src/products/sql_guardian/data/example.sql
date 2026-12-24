-- SYNTHETIC example: a migration that looks harmless in review.
BEGIN;
ALTER TABLE orders ADD COLUMN public_id uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE orders ALTER COLUMN customer_id SET NOT NULL;
CREATE INDEX orders_created_idx ON orders (created_at);
ALTER TABLE customers DROP COLUMN legacy_code;
COMMIT;

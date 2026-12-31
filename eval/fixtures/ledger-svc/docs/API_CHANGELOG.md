# Settlement API changes

## v1.3

The create_entry response includes total_cents and created_at. Refund requests
take a positive amount in cents. The service stores a signed negative entry.
The fee calculation uses basis points and rounds half up to a whole cent.

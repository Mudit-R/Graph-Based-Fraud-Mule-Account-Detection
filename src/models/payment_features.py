"""Input contract shared by temporal model training, export and serving."""

PAYMENT_KINDS = ("CASH_IN", "CASH_OUT", "DEBIT", "PAYMENT", "TRANSFER")
VOLUME_LOOKBACKS = (1, 3, 24)
FEATURE_NAMES = (
    "log_amount", "cash_in", "cash_out", "debit", "payment", "transfer",
    "hour_sin", "hour_cos", "log_prior_hour_volume", "log_prior_3h_volume",
    "log_prior_24h_volume",
)

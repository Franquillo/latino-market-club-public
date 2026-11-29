from .database import Database
from .v18127_index_policy import apply_v18127_database_indexes
from .v18128_storage_policy import apply_v18128_storage_policy

apply_v18127_database_indexes(Database)
apply_v18128_storage_policy(Database)

__all__ = ["Database"]

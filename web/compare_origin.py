"""Shared classification of completed evaluation and performance batches."""


def imported_identity(sources):
    """Distinguish an unclassified task from a task with conflicting imports."""
    # Legacy "task" rows never classified their source.
    identities = {(kind, model) for kind, model in sources if kind in ('official_test', 'vendor_test')}
    if not identities:
        return '', ''
    if len(identities) == 1:
        return next(iter(identities))
    return 'task', ''


def is_official(obj, origin):
    # Only a task without imports inherits the original object's designation.
    # Conflicting imports keep the task visible but never imply a reference.
    return origin == 'official_test' if origin else (obj or {}).get('is_official') is True

class ExtensionError(Exception):
    """Base class for skill/plugin extension failures."""


class ArchiveError(ExtensionError):
    pass


class ManifestError(ExtensionError):
    pass


class DependencyError(ExtensionError):
    pass


class ConsentError(ExtensionError):
    pass


class VersionExistsError(ExtensionError):
    pass


class ExtensionNotFoundError(ExtensionError):
    pass


class ExtensionNotVerifiedError(ExtensionError):
    pass


class ExtensionTamperedError(ExtensionError):
    pass


class CapabilityError(ExtensionError):
    pass


class CapabilityDenied(CapabilityError):
    pass


class WorkerError(ExtensionError):
    pass

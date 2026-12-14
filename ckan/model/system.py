import ckan.model.domain_object as domain_object
from typing_extensions import override


class System(domain_object.DomainObject):
    name = "system"

    @override
    def __str__(self) -> str:
        return "<%s>" % self.__class__.__name__

    @override
    def purge(self) -> None:
        pass

    @classmethod
    @override
    def by_name(
        cls, name: str | None, autoflush: bool = True, for_update: bool = False
    ):
        return System()

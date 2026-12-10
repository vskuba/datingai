from clacoto.mysql_.repository.abstract_repository import AbstractRepository


class DatingProfileRepository(AbstractRepository):
    def table_name_get(self) -> str:
        return 'profile'

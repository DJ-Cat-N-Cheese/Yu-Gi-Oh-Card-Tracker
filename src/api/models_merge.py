"""Models of merging and deleting whole collections."""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class MergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first: str = Field(description="File name of a collection")
    second: str
    name: str = Field(min_length=1, max_length=200, description="Of the new collection")
    same_storage: Literal["first", "second", "rename"] = Field(
        "rename", description="Storages with the same name: as in the first or second collection, or both, the second under a new name")
    same_copies: Literal["average", "first"] = Field(
        "average", description="Equal copies that cost differently: what all of them cost, shared, or the price of the first collection")


class MergedCollection(BaseModel):
    file: str
    copies: int
    merge_id: str = Field(description="For deleting the two old ones, and for undoing the merge")


class MergeStep(BaseModel):
    files: List[str] = Field(description="Collections that were deleted or brought back")


class CollectionDeleted(BaseModel):
    message: str
    deleted_id: str = Field(description="For ``POST /collections/deleted/{deleted_id}/restore``; the latest 20 can come back")
    copies: int


class KeptCollection(BaseModel):
    deleted_id: str
    file: str = Field(description="Its name when it was deleted")
    at: str = Field(description="When it was deleted")
    copies: Optional[int] = Field(description="Null: not known")
    taken: bool = Field(description="Another collection has this name now, so it can only come back under a new one")


class KeptCollections(BaseModel):
    collections: List[KeptCollection]


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, min_length=1, max_length=255, description="A new name, if its own is taken")


class OpenMerge(BaseModel):
    merge_id: str
    file: str = Field(description="The merged collection")
    left: List[str] = Field(description="Old collections that are still there")
    changed: List[str] = Field(description="Those of them that were changed since the merge; then ``delete-sources`` refuses")
    back: List[str] = Field(description="Old collections that ``restore-sources`` can bring back, because deleting them or bringing them back was interrupted")


class OpenMerges(BaseModel):
    merges: List[OpenMerge]

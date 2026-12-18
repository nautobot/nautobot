"""Library of generators for GraphQL."""

import logging

from django.contrib.contenttypes.fields import GenericRelation
from django.core.exceptions import ObjectDoesNotExist
import graphene
import graphene_django_optimizer as gql_optimizer
from graphene_django_optimizer.query import QueryOptimizer
from graphql import GraphQLError

from nautobot.core.graphql.types import OptimizedNautobotObjectType
from nautobot.core.graphql.utils import (
    filter_permitted_objects,
    get_filtering_args_from_filterset,
    get_permitted_pks,
    mark_permission_enforced,
    str_to_var_name,
)
from nautobot.core.utils.lookup import get_filterset_for_model
from nautobot.extras.choices import RelationshipSideChoices
from nautobot.extras.models import RelationshipAssociation

logger = logging.getLogger(__name__)
RESOLVER_PREFIX = "resolve_"


LIST_SEARCH_PARAMS_BY_SCHEMA_TYPE = {}


class NautobotQueryOptimizer(QueryOptimizer):
    """`QueryOptimizer` that prefetches generic relations without a query per related object."""

    def _optimize_field_by_name(self, store, model, selection, field_def):
        """Optimize a selected field, keeping the columns that a `GenericRelation` prefetch needs.

        For a nested one-to-many or many-to-many field, the base class prefetches the related objects with `only()`
        limited to the columns that the GraphQL query selects. For a reverse foreign key (`ManyToOneRel`) it also adds
        the foreign key column, which Django needs to match each prefetched object to its parent. It does not do the
        same for a `GenericRelation` (such as `associated_contacts` or `associated_data_compliance`), whose objects
        Django matches to their parents by the `object_id` and `content_type` fields. With those fields deferred,
        Django loads each of them with a separate query for every prefetched object: an N+1 that grows with the
        number of related objects.

        This override handles `GenericRelation` fields the same way as the base class handles one-to-many fields, but
        adds both fields to `only()`. It delegates every other field to the base class. It overrides a private method
        of `graphene_django_optimizer`, so check it when upgrading that library.
        """
        name = self._get_name_from_resolver(field_def.resolve)
        model_field = self._get_model_field_from_name(model, name) if name else None
        if not isinstance(model_field, GenericRelation):
            return super()._optimize_field_by_name(store, model, selection, field_def)

        field_store = self._optimize_gql_selections(self._get_type(field_def), selection)
        field_store.only(model_field.object_id_field_name)
        field_store.only(model_field.content_type_field_name)
        store.prefetch_related(name, field_store, model_field.related_model.objects.all())
        return True


def optimize_query(queryset, info, **options):
    """Optimize `queryset` for the fields selected in `info`; a drop-in for `graphene_django_optimizer.query()`."""
    # TODO: This is a workaround for a bug in graphene-django-optimizer.
    # If/When a graphene-django-optimizer release includes https://github.com/tfoxy/graphene-django-optimizer/pull/103,
    # use the line below instead and remove `NautobotQueryOptimizer` above.
    # return gql_optimizer.query(queryset, info, **options)

    return NautobotQueryOptimizer(info, **options).optimize(queryset)


def _graphql_selection_requests_field(info, field_name):
    """Return True if the immediate selection set of this GraphQL field requests `field_name`."""
    for node in info.field_nodes:
        if not node.selection_set:
            continue
        for selection in node.selection_set.selections:
            if getattr(selection, "name", None) and selection.name.value == field_name:
                return True
    return False


def optimize_config_context(queryset, info):
    """Annotate config context data on the root queryset when GraphQL requests config_context.

    ConfigContextModel.get_config_context() short-circuits when config_context_data is annotated,
    so this eliminates a per-object ConfigContext.get_for_object() query (and its related FK lookups).
    """
    if hasattr(queryset, "annotate_config_context_data") and _graphql_selection_requests_field(info, "config_context"):
        return queryset.annotate_config_context_data()
    return queryset


def generate_restricted_queryset():
    """
    Generate a function to return a restricted queryset compatible with the internal permissions system.

    Note that for built-in models such as ContentType the queryset has no `restrict` method, so we have to
    fail gracefully in that case.
    """

    def get_queryset(cls, queryset, info):
        if not hasattr(queryset, "restrict"):
            logger.debug(f"Queryset {queryset} is not restrictable")
            return queryset
        return queryset.restrict(info.context.user, "view")

    return get_queryset


def generate_null_choices_resolver(name, resolver_name):
    """
    Generate function to resolve appropriate type when a field has `null=False` (default), `blank=True`, and
    `choices` defined.

    Args:
        name (str): name of the field to resolve
        resolver_name (str): name of the resolver as declare in DjangoObjectType
    """

    def resolve_fields_w_choices(model, info, **kwargs):
        field_value = getattr(model, name)
        if field_value:
            return field_value
        return None

    resolve_fields_w_choices.__name__ = resolver_name
    return resolve_fields_w_choices


def _make_filter_cache_key(kwargs):
    """Build a hashable cache key from filter kwargs."""
    items = []
    for k, v in sorted(kwargs.items()):
        if isinstance(v, list):
            v = tuple(v)
        items.append((k, v))
    return tuple(items)


def generate_filter_resolver(schema_type, resolver_name, field_name):
    """
    Generate function to resolve filtering of ManyToOne and ManyToMany related objects.

    Args:
        schema_type (DjangoObjectType): DjangoObjectType for a given model
        resolver_name (str): name of the resolver
        field_name (str): name of ManyToOneField, ManyToManyRel, or ManyToOneRel field to filter
    """
    filterset_class = schema_type._meta.filterset_class

    @gql_optimizer.resolver_hints(model_field=field_name)
    def resolve_filter(self, info, **kwargs):
        field = getattr(self, field_name)
        related_model = field.model

        # Object-permission enforcement: the related manager (`field`) is prefetched by the optimizer, so we
        # keep it intact and filter the loaded objects in Python against the user's permitted PKs, rather than
        # re-querying with `restrict()` (which would defeat the prefetch and cause N+1 queries).
        # `None` means unrestricted access, in which case no permission filtering is applied.
        permitted_ids = get_permitted_pks(info, related_model)

        if not filterset_class or not kwargs:
            objects = field.all()
            if permitted_ids is None:
                return objects
            return [obj for obj in objects if obj.pk in permitted_ids]

        # Backwards-compatibility with Nautobot v2 - "_type" as a (now deprecated) alias for "type" filter
        if "_type" in kwargs:
            _type = kwargs.pop("_type")
            if "type" not in kwargs:
                kwargs["type"] = _type

        if not hasattr(info.context, "_gql_filter_cache"):
            info.context._gql_filter_cache = {}

        cache_key = (related_model._meta.label, field_name, _make_filter_cache_key(kwargs))

        if cache_key not in info.context._gql_filter_cache:
            resolved_obj = filterset_class(kwargs, related_model.objects.all())

            if resolved_obj.errors:
                raise GraphQLError(str(dict(resolved_obj.errors)))

            # Cache the filterset evaluation per request to avoid N+1 queries.
            info.context._gql_filter_cache[cache_key] = set(resolved_obj.qs.values_list("pk", flat=True))

        matching_ids = info.context._gql_filter_cache[cache_key]
        return [
            obj for obj in field.all() if obj.pk in matching_ids and (permitted_ids is None or obj.pk in permitted_ids)
        ]

    resolve_filter.__name__ = resolver_name
    return mark_permission_enforced(resolve_filter)


def generate_custom_field_resolver(key, resolver_name):
    """Generate function to resolve each custom field within each DjangoObjectType.

    Args:
        key (str): unique key of the custom field to resolve
        resolver_name (str): name of the resolver as declare in DjangoObjectType
    """

    def resolve_custom_field(self, info, **kwargs):
        return self.cf.get(key, None)

    resolve_custom_field.__name__ = resolver_name
    return resolve_custom_field


def generate_single_relation_resolver(field_name, resolver_name):
    """Generate a resolver for a reverse one-to-one relation that enforces view permissions on the related object.

    graphene-django resolves reverse one-to-one relations with a default resolver that does not apply object
    permissions. This resolver returns the related object only if the requesting user is permitted to view it
    (and `None` if there is no related object or it is not viewable). The permission check reuses the
    per-request permitted-PK cache, so it does not add a query per object.

    Args:
        field_name (str): accessor name of the reverse one-to-one relation (e.g. `installed_module`)
        resolver_name (str): name of the resolver as declared on the DjangoObjectType
    """

    @gql_optimizer.resolver_hints(model_field=field_name)
    def resolve_single_relation(self, info, **kwargs):
        try:
            related_obj = getattr(self, field_name)
        except ObjectDoesNotExist:
            return None
        return filter_permitted_objects(info, related_obj)

    resolve_single_relation.__name__ = resolver_name
    return mark_permission_enforced(resolve_single_relation)


def generate_fk_resolver(field_name, resolver_name, related_model):
    """Generate a resolver for a forward FK / one-to-one field that enforces view permissions on the related object.

    graphene-django resolves forward FK / one-to-one fields with a default resolver that does not apply
    object permissions, and we intentionally do not override `get_queryset` (see
    `nautobot.core.graphql.types.OptimizedNautobotObjectType`). This resolver returns the related object
    (already loaded via `select_related` by the optimizer) only if the requesting user is permitted to view
    it, and `None` otherwise. The permission check reuses the per-request permitted-PK cache, so it does not
    add a query per object.

    Args:
        field_name (str): name of the FK / one-to-one field to resolve
        resolver_name (str): name of the resolver as declared on the DjangoObjectType
        related_model (Model): the Django model referenced by the FK / one-to-one field
    """

    @gql_optimizer.resolver_hints(model_field=field_name)
    def resolve_fk(self, info, **kwargs):
        related_obj = getattr(self, field_name)
        if related_obj is None:
            return None
        permitted_ids = get_permitted_pks(info, related_model)
        if permitted_ids is None or related_obj.pk in permitted_ids:
            return related_obj
        return None

    resolve_fk.__name__ = resolver_name
    return mark_permission_enforced(resolve_fk)


def generate_computed_field_resolver(name, resolver_name):
    """Generate an instance method for resolving an individual computed field within a given DjangoObjectType.

    Args:
        name (str): name of the computed field to resolve
        resolver_name (str): name of the resolver as declare in DjangoObjectType
    """

    def resolve_computed_field(self, info, **kwargs):
        return self.get_computed_field(key=name, user=getattr(info.context, "user", None))

    resolve_computed_field.__name__ = resolver_name
    return resolve_computed_field


def generate_relationship_resolver(name, resolver_name, relationship, side, peer_model):
    """Generate function to resolve each custom relationship within each DjangoObjectType.

    Args:
        name (str): name of the custom field to resolve
        resolver_name (str): name of the resolver as declare in DjangoObjectType
        relationship (Relationship): Relationship object to generate a resolver for
        side (str): side of the relationship to use for the resolver
        peer_model (Model): Django Model of the peer of this relationship
    """

    def resolve_relationship(self, info, **kwargs):
        """Return a queryset or an object depending on the type of the relationship."""
        peer_side = RelationshipSideChoices.OPPOSITE[side]
        query_params = {"relationship": relationship}
        # https://github.com/nautobot/nautobot/issues/1228
        # If querying for **only** the ID of the related object, for example:
        # { device(id:"...") { ... rel_my_relationship { id } } }
        # we will get this exception:
        # TypeError: Cannot call select_related() after .values() or .values_list()
        # This appears to be a bug in graphene_django_optimizer but I haven't found a known issue on GitHub.
        # For now we just work around it by catching the exception and retrying without optimization, below...
        if not relationship.symmetric:
            # Get the objects on the other side of this relationship
            query_params[f"{side}_id"] = self.pk

            try:
                queryset_ids = optimize_query(
                    RelationshipAssociation.objects.filter(**query_params).values_list(f"{peer_side}_id", flat=True),
                    info,
                )
            except TypeError:
                logger.debug("Caught TypeError in graphene_django_optimizer, falling back to un-optimized query")
                queryset_ids = RelationshipAssociation.objects.filter(**query_params).values_list(
                    f"{peer_side}_id", flat=True
                )
        else:
            # Get objects that are peers for this relationship, regardless of side
            try:
                queryset_ids = list(
                    optimize_query(
                        RelationshipAssociation.objects.filter(source_id=self.pk, **query_params).values_list(
                            "destination_id", flat=True
                        ),
                        info,
                    )
                )
                queryset_ids += list(
                    optimize_query(
                        RelationshipAssociation.objects.filter(destination_id=self.pk, **query_params).values_list(
                            "source_id", flat=True
                        ),
                        info,
                    )
                )
            except TypeError:
                logger.debug("Caught TypeError in graphene_django_optimizer, falling back to un-optimized query")
                queryset_ids = list(
                    RelationshipAssociation.objects.filter(source_id=self.pk, **query_params).values_list(
                        "destination_id", flat=True
                    ),
                )
                queryset_ids += list(
                    RelationshipAssociation.objects.filter(destination_id=self.pk, **query_params).values_list(
                        "source_id", flat=True
                    ),
                )

        # Object-permission enforcement on the remote model. This resolver already issues a fresh query per
        # parent object, so `restrict()` only adds a WHERE clause here and does not introduce extra queries.
        peer_queryset = peer_model.objects.filter(id__in=queryset_ids)
        if hasattr(peer_queryset, "restrict"):
            peer_queryset = peer_queryset.restrict(info.context.user, "view")

        if relationship.has_many(peer_side):
            return optimize_query(peer_queryset, info)

        # Also apparently a graphene_django_optimizer bug - in the same query case as described above, here we may see:
        # AttributeError: object has no attribute "only"
        try:
            return optimize_query(peer_queryset.first(), info)
        except AttributeError:
            logger.debug("Caught AttributeError in graphene_django_optimizer, falling back to un-optimized query")
            return peer_queryset.first()

    resolve_relationship.__name__ = resolver_name
    return mark_permission_enforced(resolve_relationship)


def generate_schema_type(app_name: str, model: object) -> OptimizedNautobotObjectType:
    """
    Take a Django model and generate a Graphene Type class definition.

    Args:
        app_name (str): name of the application or plugin the Model is part of.
        model (object): Django Model

    Example:
        For a model with a name of "Device", the following class definition is generated:

        class DeviceType(OptimizedNautobotObjectType):
            Meta:
                model = Device
                fields = ["__all__"]

        If a FilterSet exists for this model at
        '<app_name>.filters.<ModelName>FilterSet' the filterset will be stored in
        filterset_class as follows:

        class DeviceType(OptimizedNautobotObjectType):
            Meta:
                model = Device
                fields = ["__all__"]
                filterset_class = DeviceFilterSet
    """

    main_attrs = {}
    # TODO 4.0: pass `exclude` for any field in the model's `sensitive_fields` rather than `"__all__"`.
    meta_attrs = {"model": model, "fields": "__all__"}

    # We'll attempt to find a FilterSet corresponding to the model
    # Not all models have a FilterSet defined so the function return none if it can't find a filterset
    meta_attrs["filterset_class"] = get_filterset_for_model(model)

    main_attrs["Meta"] = type("Meta", (object,), meta_attrs)

    schema_type = type(f"{model.__name__}Type", (OptimizedNautobotObjectType,), main_attrs)
    return schema_type


def generate_list_search_parameters(schema_type):
    """Generate list of query parameters for the list resolver based on a filterset."""

    if schema_type in LIST_SEARCH_PARAMS_BY_SCHEMA_TYPE:
        return LIST_SEARCH_PARAMS_BY_SCHEMA_TYPE[schema_type]

    search_params = {
        "limit": graphene.Int(),
        "offset": graphene.Int(),
    }
    if schema_type._meta.filterset_class is not None:
        search_params.update(
            get_filtering_args_from_filterset(
                schema_type._meta.filterset_class,
            )
        )

    LIST_SEARCH_PARAMS_BY_SCHEMA_TYPE[schema_type] = search_params

    return search_params


def generate_single_item_resolver(schema_type, resolver_name):
    """Generate a resolver for a single element of schema_type

    Args:
        schema_type (DjangoObjectType): DjangoObjectType for a given model
        resolver_name (str): name of the resolver

    Returns:
        (func): Resolver function for a single element
    """
    model = schema_type._meta.model

    def single_resolver(self, info, **kwargs):
        obj_id = kwargs.get("id", None)
        if obj_id:
            queryset = model.objects.all()
            if hasattr(queryset, "restrict"):
                queryset = queryset.restrict(info.context.user, "view")
            queryset = optimize_config_context(queryset, info)
            return optimize_query(queryset.filter(pk=obj_id), info).first()
        return None

    single_resolver.__name__ = resolver_name
    return single_resolver


def generate_list_resolver(schema_type, resolver_name):
    """
    Generate resolver for a list of schema_type.

    If a filterset_class is associated with the schema_type,
    the resolver will pass all arguments received to the FilterSet
    If not, it will return a restricted queryset for all objects

    Args:
        schema_type (DjangoObjectType): DjangoObjectType for a given model
        resolver_name (str): name of the resolver

    Returns:
        (func): Resolver function for list of element
    """
    model = schema_type._meta.model

    def list_resolver(self, info, limit=None, offset=None, **kwargs):
        filterset_class = schema_type._meta.filterset_class

        # Backwards-compatibility with Nautobot v2 - "_type" as a (now deprecated) alias for "type" filter
        if "_type" in kwargs:
            _type = kwargs.pop("_type")
            if "type" not in kwargs:
                kwargs["type"] = _type

        queryset = model.objects.all()
        if hasattr(queryset, "restrict"):
            queryset = queryset.restrict(info.context.user, "view")

        queryset = optimize_config_context(queryset, info)

        if filterset_class is not None:
            resolved_obj = filterset_class(kwargs, queryset)

            # Check result filter for errors.
            if resolved_obj.errors:
                errors = {}

                # Build error message from results
                # Error messages are collected from each filter object
                for key in resolved_obj.errors:
                    errors[key] = resolved_obj.errors[key]

                # Raising this exception will send the error message in the response of the GraphQL request
                raise GraphQLError(str(errors))
            qs = resolved_obj.qs.all()

        else:
            qs = queryset

        if offset:
            qs = qs[offset:]

        if limit:
            qs = qs[:limit]

        return optimize_query(qs, info)

    list_resolver.__name__ = resolver_name
    return list_resolver


def generate_attrs_for_schema_type(schema_type):
    """Generate both attributes and resolvers for a given schema_type.

    Args:
        schema_type (DjangoObjectType): DjangoObjectType for a given model

    Returns:
        (dict): Dict of attributes ready to merge into the QueryMixin class
    """
    attrs = {}
    model = schema_type._meta.model

    single_item_name = str_to_var_name(model._meta.verbose_name)
    list_name = str_to_var_name(model._meta.verbose_name_plural)

    # Define Attributes for single item and list with their search parameters
    search_params = generate_list_search_parameters(schema_type)
    attrs[single_item_name] = graphene.Field(schema_type, id=graphene.ID())
    # TODO: refactor to use DjangoListField instead of graphene.List (https://github.com/nautobot/nautobot/issues/4690)
    attrs[list_name] = graphene.List(schema_type, **search_params)

    # Define Resolvers for both single item and list
    single_item_resolver_name = f"{RESOLVER_PREFIX}{single_item_name}"
    list_resolver_name = f"{RESOLVER_PREFIX}{list_name}"
    attrs[single_item_resolver_name] = generate_single_item_resolver(schema_type, single_item_resolver_name)
    attrs[list_resolver_name] = generate_list_resolver(schema_type, list_resolver_name)

    return attrs

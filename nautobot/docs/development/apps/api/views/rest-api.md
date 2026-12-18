# Adding REST API Endpoints

Apps can declare custom endpoints on Nautobot's REST API to retrieve or manipulate models or other data. These behave very similarly to views, except that instead of rendering arbitrary content using a template, data is returned in JSON format using a serializer. Nautobot uses the [Django REST Framework](https://www.django-rest-framework.org/), which makes writing API serializers and views very simple.

First, create a serializer for the `Animal` model, in `api/serializers.py`:

```python
# api/serializers.py
from nautobot.apps.api import ValidatedModelSerializer

from nautobot_animal_sounds.models import Animal


class AnimalSerializer(ValidatedModelSerializer):
    """API serializer for interacting with Animal objects."""

    class Meta:
        model = Animal
        fields = "__all__"
```

!!! tip
    For more full-featured models, you should use one of the other base classes from `nautobot.apps.api` such as `NautobotModelSerializer`.

### Additional and Opt-In Fields

+++ 3.3.1

`fields = "__all__"` does not select reverse relations, such as the Habitats that refer to an Animal. To include such a field, list it in `Meta.additional_fields`, which adds the fields after those that `Meta.fields` selects. A field that is expensive to compute can be listed in `Meta.opt_in_fields` as well, so that a `GET` request includes it only if its `include` query parameter names it, for example `?include=habitats`:

```python
class AnimalSerializer(NautobotModelSerializer):
    class Meta:
        model = Animal
        fields = "__all__"
        additional_fields = ["habitats"]
        opt_in_fields = ["habitats"]
```

List only the serializer's own fields: those of its base classes, such as `custom_fields` and the opt-in `computed_fields` of `NautobotModelSerializer`, are added automatically.

!!! warning "Deprecated"
    The `extend_field_names()` method of the serializer base classes is deprecated as of Nautobot 3.3.1. Instead of calling it from `get_field_names()`, list the fields in `Meta.additional_fields`, and in `Meta.opt_in_fields` if they are opt-in.

Next, create a generic API view set that allows basic CRUD (create, read, update, and delete) operations for Animal instances. This is defined in `api/views.py`:

```python
# api/views.py
from nautobot.apps.api import ModelViewSet

from nautobot_animal_sounds.models import Animal
from .serializers import AnimalSerializer


class AnimalViewSet(ModelViewSet):
    """API viewset for interacting with Animal objects."""

    queryset = Animal.objects.all()
    serializer_class = AnimalSerializer
```

!!! tip
    For more full-featured models, you should probably use `nautobot.apps.api.NautobotModelViewSet` as a base class.

!!! tip
    As of Nautobot v2.4.0, Nautobot's `ModelViewSet` and related classes attempt to automatically optimize the provided `queryset` with calls to `select_related()` for foreign keys and `prefetch_related()` for many-to-many relations, so in most cases you do **not** need to explicitly call those methods on the `queryset` in your viewset definition. You may still need to add explicit queryset optimization if your serializer class needs to perform nested attribute lookups, as the automatic logic currently only understands how to optimize directly related lookups.

Finally, register a URL for our endpoint in `api/urls.py`. This file **must** define a variable named `urlpatterns`.

```python
# api/urls.py
from rest_framework import routers

from .views import AnimalViewSet


router = routers.DefaultRouter()
router.register("animals", AnimalViewSet)
urlpatterns = router.urls
```

With these three components in place, we can request `/api/plugins/animal-sounds/animals/` to retrieve a list of all Animal objects defined.

![Nautobot REST API app endpoint](../../../../media/apps/app_rest_api_endpoint.png)

!!! warning
    This example is provided as a minimal reference implementation only. It does not address authentication, performance, or the myriad of other concerns that app authors should have.

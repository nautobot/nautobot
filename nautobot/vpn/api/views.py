"""API views for the vpn models."""

from collections import Counter
from itertools import islice

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema, OpenApiParameter
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.serializers import IntegerField, ListSerializer

from nautobot.core.api.authentication import TokenPermissions
from nautobot.core.api.views import ModelViewSet
from nautobot.core.constants import MAX_PAGE_SIZE_DEFAULT
from nautobot.core.forms.utils import compress_range, format_numeric_range
from nautobot.core.utils.config import get_settings_or_config
from nautobot.extras.api.views import NautobotModelViewSet

from .. import filters, models
from ..api import serializers


def repeated_values(values):
    """Return the values that occur more than once in `values`, sorted."""
    return sorted(value for value, count in Counter(values).items() if count > 1)


class VPNProfileViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNProfile viewset."""

    queryset = models.VPNProfile.objects.all()
    serializer_class = serializers.VPNProfileSerializer
    filterset_class = filters.VPNProfileFilterSet


class VPNPhase1PolicyViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNPhase1Policy viewset."""

    queryset = models.VPNPhase1Policy.objects.all()
    serializer_class = serializers.VPNPhase1PolicySerializer
    filterset_class = filters.VPNPhase1PolicyFilterSet


class VPNPhase2PolicyViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNPhase2Policy viewset."""

    queryset = models.VPNPhase2Policy.objects.all()
    serializer_class = serializers.VPNPhase2PolicySerializer
    filterset_class = filters.VPNPhase2PolicyFilterSet


class VPNProfilePhase1PolicyAssignmentViewSet(ModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNProfilePhase1PolicyAssignment viewset."""

    queryset = models.VPNProfilePhase1PolicyAssignment.objects.all()
    serializer_class = serializers.VPNProfilePhase1PolicyAssignmentSerializer
    filterset_class = filters.VPNProfilePhase1PolicyAssignmentFilterSet


class VPNProfilePhase2PolicyAssignmentViewSet(ModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNProfilePhase2PolicyAssignment viewset."""

    queryset = models.VPNProfilePhase2PolicyAssignment.objects.all()
    serializer_class = serializers.VPNProfilePhase2PolicyAssignmentSerializer
    filterset_class = filters.VPNProfilePhase2PolicyAssignmentFilterSet


class VPNGroupViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNGroup viewset."""

    queryset = models.VPNGroup.objects.all()
    serializer_class = serializers.VPNGroupSerializer
    filterset_class = filters.VPNGroupFilterSet

    class AvailableVPNIdPermissions(TokenPermissions):
        """As nautobot.core.api.authentication.TokenPermissions, but enforcing `view_vpn` and `add_vpn` permission."""

        perms_map = {
            "GET": ["vpn.view_vpngroup", "vpn.view_vpn"],
            "POST": ["vpn.view_vpngroup", "vpn.view_vpn", "vpn.add_vpn"],
        }

    # Neither method paginates or sorts its results, so of the list parameters only `limit` applies, and only to a GET.
    @extend_schema(
        methods=["get"],
        parameters=[OpenApiParameter(name, exclude=True) for name in ("offset", "sort")],
        responses={200: ListSerializer(child=IntegerField())},
    )
    @extend_schema(
        methods=["post"],
        parameters=[OpenApiParameter(name, exclude=True) for name in ("limit", "offset", "sort")],
        responses={201: serializers.VPNSerializer(many=True)},
        request=serializers.VPNSerializer(many=True),
    )
    @action(
        detail=True,
        name="Available VPN IDs",
        url_path="available-vpn-ids",
        methods=["get", "post"],
        permission_classes=[AvailableVPNIdPermissions],
        filterset_class=None,
        queryset=models.VPN.objects.all(),
    )
    def available_vpn_ids(self, request, pk=None):
        """
        List the free VPN IDs in a VPN group, lowest first, or create VPNs that use them.

        A GET returns as many IDs as `limit` allows, by the same rules as list endpoints, except that there is always a
        maximum, as a range can hold millions of free IDs. Results are not paginated.
        A POST takes a VPN or a list of VPNs, and always returns a list. VPNs without a `vpn_id` get the lowest free IDs.
        """
        vpn_group = get_object_or_404(models.VPNGroup.objects.restrict(request.user), pk=pk)

        if request.method == "POST":
            return self._create_vpns_with_available_ids(request, vpn_group)

        # List endpoints have no maximum when MAX_PAGE_SIZE is disabled, but this one needs one in any case.
        max_limit = get_settings_or_config("MAX_PAGE_SIZE", fallback=MAX_PAGE_SIZE_DEFAULT) or MAX_PAGE_SIZE_DEFAULT
        limit = min(self.paginator.get_limit(request) or max_limit, max_limit)
        vpn_ids = list(islice(vpn_group.iter_available_vpn_ids(), limit))
        return Response({"count": len(vpn_ids), "next": None, "previous": None, "results": vpn_ids})

    def _create_vpns_with_available_ids(self, request, vpn_group):
        requested_vpns = request.data if isinstance(request.data, list) else [request.data]
        if not all(isinstance(requested_vpn, dict) for requested_vpn in requested_vpns):
            return Response({"detail": "Expected a VPN or a list of VPNs."}, status=status.HTTP_400_BAD_REQUEST)
        # Work on copies, so that the request data itself is left as it was received.
        requested_vpns = [requested_vpn.copy() for requested_vpn in requested_vpns]

        explicit_vpn_ids = []
        for requested_vpn in requested_vpns:
            if str(requested_vpn.get("vpn_group", vpn_group.pk)) != str(vpn_group.pk):
                return Response(
                    {"detail": f"Only VPN group {vpn_group} is permitted."}, status=status.HTTP_400_BAD_REQUEST
                )
            requested_vpn["vpn_group"] = vpn_group.pk
            if vpn_group.service_type:
                requested_vpn.setdefault("service_type", vpn_group.service_type)
            if "vpn_id" in requested_vpn:
                vpn_id = models.numeric_vpn_id(str(requested_vpn["vpn_id"]))
                # An identifier that isn't a number is rejected when its VPN is validated, below.
                if vpn_id is not None:
                    explicit_vpn_ids.append(vpn_id)

        # Two new VPNs with the same identifier would each pass validation, but not both save, so check this first.
        duplicate_vpn_ids = repeated_values(explicit_vpn_ids)
        if duplicate_vpn_ids:
            detail = f"VPN IDs requested more than once: {format_numeric_range(compress_range(duplicate_vpn_ids))}."
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)

        with cache.lock(
            f"nautobot.vpn.api.views.available_vpn_ids.{vpn_group.pk}",
            blocking_timeout=5,
            timeout=settings.REDIS_LOCK_TIMEOUT,
        ):
            used_vpn_ids = list(
                vpn_group.vpns.filter(vpn_id_numeric__in=explicit_vpn_ids).values_list("vpn_id_numeric", flat=True)
            )
            if used_vpn_ids:
                detail = (
                    f"VPN IDs already in use in VPN group {vpn_group}: "
                    f"{format_numeric_range(compress_range(used_vpn_ids))}."
                )
                return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)

            automatic_vpns = [requested_vpn for requested_vpn in requested_vpns if "vpn_id" not in requested_vpn]
            reserved_vpn_ids = set(explicit_vpn_ids)
            free_vpn_ids = (vpn_id for vpn_id in vpn_group.iter_available_vpn_ids() if vpn_id not in reserved_vpn_ids)
            vpn_ids = list(islice(free_vpn_ids, len(automatic_vpns)))
            if len(vpn_ids) < len(automatic_vpns):
                detail = (
                    f"An insufficient number of VPN IDs are available within the VPN group {vpn_group} "
                    f"({len(automatic_vpns)} requested, {len(vpn_ids)} available)."
                )
                return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)
            for requested_vpn, vpn_id in zip(automatic_vpns, vpn_ids, strict=True):
                requested_vpn["vpn_id"] = str(vpn_id)

            serializer = serializers.VPNSerializer(
                data=requested_vpns, many=True, context={"request": request, "depth": 0}
            )
            serializer.is_valid(raise_exception=True)
            # As with identifiers, two new VPNs with the same name would each pass validation, but not both save.
            duplicate_names = repeated_values(validated_vpn["name"] for validated_vpn in serializer.validated_data)
            if duplicate_names:
                detail = f"VPN names requested more than once: {', '.join(duplicate_names)}."
                return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)

            try:
                self.perform_create(serializer)
            except IntegrityError as error:
                # Another request saved a conflicting VPN, for example with the same name, after these were validated.
                self.logger.info(f"Creating VPNs in VPN group {vpn_group} failed on a concurrent change: {error}")
                detail = (
                    "The VPNs conflict with a change saved by another request at the same time, so none were created. "
                    "Please try again."
                )
                return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)

        data = serializer.data
        return Response(
            {"count": len(data), "next": None, "previous": None, "results": data}, status=status.HTTP_201_CREATED
        )


class VPNViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPN viewset."""

    queryset = models.VPN.objects.all()
    serializer_class = serializers.VPNSerializer
    filterset_class = filters.VPNFilterSet


class VPNTunnelViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNTunnel viewset."""

    queryset = models.VPNTunnel.objects.all()
    serializer_class = serializers.VPNTunnelSerializer
    filterset_class = filters.VPNTunnelFilterSet


class VPNTunnelEndpointViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNTunnelEndpoint viewset."""

    queryset = models.VPNTunnelEndpoint.objects.all()
    serializer_class = serializers.VPNTunnelEndpointSerializer
    filterset_class = filters.VPNTunnelEndpointFilterSet


class VPNTerminationViewSet(NautobotModelViewSet):  # pylint: disable=too-many-ancestors
    """VPNTermination viewset."""

    queryset = models.VPNTermination.objects.select_related(
        "vpn",
        "vlan",
        "interface",
        "vm_interface",
    )
    serializer_class = serializers.VPNTerminationSerializer
    filterset_class = filters.VPNTerminationFilterSet

from typing import cast

from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from api.dtos.auth import (
    LoginRequestDTO,
    LoginResponseDTO,
    LogoutRequestDTO,
    RegisterWorkerRequestDTO,
    TokenRefreshRequestDTO,
    TokenRefreshResponseDTO,
)
from api.dtos.common import ProblemDetailDTO
from api.dtos.users import UserResponseDTO
from api.exceptions import problem_detail_response
from api.models import User
from api.services import users as user_service


class RegisterView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Auth"],
        request=RegisterWorkerRequestDTO,
        responses={201: UserResponseDTO, 400: ProblemDetailDTO},
    )
    def post(self, request):
        dto = RegisterWorkerRequestDTO(data=request.data)
        dto.is_valid(raise_exception=True)
        data = cast(dict[str, str], dto.validated_data)

        if User.objects.filter(username__iexact=data["username"]).exists():
            return problem_detail_response(
                status.HTTP_400_BAD_REQUEST,
                "A user with this username already exists.",
                "username_taken",
            )

        candidate = User(
            username=data["username"],
            email=data["email"],
            first_name=data["first_name"],
            last_name=data["last_name"],
        )
        try:
            validate_password(data["password"], user=candidate)
        except DjangoValidationError as exc:
            detail = exc.messages[0] if exc.messages else str(exc)
            return problem_detail_response(
                status.HTTP_400_BAD_REQUEST, detail, "weak_password"
            )

        try:
            user = user_service.create_user(
                username=data["username"],
                password=data["password"],
                email=data["email"],
                first_name=data["first_name"],
                last_name=data["last_name"],
                role="WORKER",
            )
        except DjangoValidationError as exc:
            if getattr(exc, "code", None) == "duplicate_username":
                return problem_detail_response(
                    status.HTTP_400_BAD_REQUEST,
                    "A user with this username already exists.",
                    "username_taken",
                )
            raise

        return Response(
            UserResponseDTO(user).data, status=status.HTTP_201_CREATED
        )


class LoginView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Auth"],
        request=LoginRequestDTO,
        responses={200: LoginResponseDTO, 400: ProblemDetailDTO, 401: ProblemDetailDTO},
    )
    def post(self, request):
        dto = LoginRequestDTO(data=request.data)
        dto.is_valid(raise_exception=True)
        credentials = cast(dict[str, str], dto.validated_data)
        authenticated_user = authenticate(
            request=request,
            username=credentials["username"],
            password=credentials["password"],
        )
        if not isinstance(authenticated_user, User) or not authenticated_user.is_active:
            return problem_detail_response(
                status.HTTP_401_UNAUTHORIZED,
                "Invalid username or password.",
                "invalid_credentials",
            )

        user = authenticated_user
        refresh = RefreshToken.for_user(user)
        response_data = {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user": {
                "id": user.id,
                "username": user.username,
                "role": user.role,
            },
        }
        return Response(
            LoginResponseDTO(response_data).data, status=status.HTTP_200_OK
        )


class TokenRefreshView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Auth"],
        request=TokenRefreshRequestDTO,
        responses={
            200: TokenRefreshResponseDTO,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
        },
    )
    def post(self, request):
        dto = TokenRefreshRequestDTO(data=request.data)
        dto.is_valid(raise_exception=True)
        try:
            token_data = TokenRefreshSerializer(
                data=cast(dict[str, str], dto.validated_data)
            )
            token_data.is_valid(raise_exception=True)
        except (TokenError, InvalidToken):
            return problem_detail_response(
                status.HTTP_401_UNAUTHORIZED,
                "The refresh token is invalid or expired.",
                "invalid_refresh_token",
            )
        return Response(
            TokenRefreshResponseDTO(token_data.validated_data).data,
            status=status.HTTP_200_OK,
        )


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Auth"],
        request=LogoutRequestDTO,
        responses={
            204: None,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
        },
    )
    def post(self, request):
        dto = LogoutRequestDTO(data=request.data)
        dto.is_valid(raise_exception=True)
        try:
            RefreshToken(
                cast(dict[str, str], dto.validated_data)["refresh"]
            ).blacklist()
        except TokenError:
            return problem_detail_response(
                status.HTTP_400_BAD_REQUEST,
                "The refresh token is invalid, expired, or already blacklisted.",
                "invalid_token",
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

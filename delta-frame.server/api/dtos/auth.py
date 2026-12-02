from rest_framework import serializers


class RegisterWorkerRequestDTO(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True)
    email = serializers.EmailField(allow_blank=True)
    first_name = serializers.CharField(max_length=150, allow_blank=True)
    last_name = serializers.CharField(max_length=150, allow_blank=True)


class LoginRequestDTO(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True)


class TokenRefreshRequestDTO(serializers.Serializer):
    refresh = serializers.CharField()


class LogoutRequestDTO(serializers.Serializer):
    refresh = serializers.CharField()


class LoginUserDTO(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()
    role = serializers.CharField()


class LoginResponseDTO(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()
    user = LoginUserDTO()


class TokenRefreshResponseDTO(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField(required=False)

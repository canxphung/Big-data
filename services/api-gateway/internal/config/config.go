package config

import (
	"fmt"
	"log"
	"strings"
	"time"

	"github.com/joho/godotenv"
	"github.com/spf13/viper"
)

// Config holds all configuration for our application
type Config struct {
	Server   ServerConfig
	Services ServicesConfig
	JWT      JWTConfig
	Auth     AuthConfig
	CORS     CORSConfig
	Logging  LoggingConfig
}

// ServerConfig holds all server-related configuration
type ServerConfig struct {
	Port            string
	ReadTimeout     time.Duration
	WriteTimeout    time.Duration
	ShutdownTimeout time.Duration
}

// ServicesConfig holds the URLs for all microservices
type ServicesConfig struct {
	UserAuthServiceURL      string
	CoreOperationServiceURL string
	AIServiceURL            string
}

// JWTConfig holds JWT configuration
type JWTConfig struct {
	SecretKey              string
	ExpirationMinutes      int
	RefreshExpirationHours int
}

// AuthConfig holds authorization rules enforced by the gateway
type AuthConfig struct {
	// CoreWriteRoles: role được phép gọi method ghi (POST/PUT/PATCH/DELETE) tới core-operations.
	CoreWriteRoles []string
}

type CORSConfig struct {
	AllowedOrigins []string
}

// MinJWTSecretLength là độ dài tối thiểu của secret HS256 dùng chung với auth service.
const MinJWTSecretLength = 32

// Các chuỗi mẫu từng nằm trong repo/tài liệu: ai cũng biết nên không được dùng làm secret.
var knownPlaceholderSecrets = []string{
	"dev-secret-key-change-in-production",
	"your-secret-key-here-change-this-in-production",
	"your-secret-key",
	"secret",
	"changeme",
}

// ValidateJWTSecret từ chối secret rỗng, quá ngắn hoặc là chuỗi mẫu công khai.
func ValidateJWTSecret(secret string) error {
	if secret == "" {
		return fmt.Errorf("JWT secret is required (JWT_SECRET)")
	}
	for _, placeholder := range knownPlaceholderSecrets {
		if strings.EqualFold(secret, placeholder) {
			return fmt.Errorf("JWT secret is a public placeholder; generate one with: openssl rand -hex 32")
		}
	}
	if len(secret) < MinJWTSecretLength {
		return fmt.Errorf("JWT secret must be at least %d characters", MinJWTSecretLength)
	}
	return nil
}

// ParseRoles tách danh sách role phân cách bởi dấu phẩy, bỏ khoảng trắng và phần tử rỗng.
func ParseRoles(value string) []string {
	var roles []string
	for _, role := range strings.Split(value, ",") {
		if role = strings.TrimSpace(role); role != "" {
			roles = append(roles, role)
		}
	}
	return roles
}

// ParseList đọc một danh sách từ chuỗi phân tách bằng dấu phẩy (biến môi trường) hoặc list YAML (config.yaml).
// viper.GetString trả "" cho list YAML, nên không dùng được cho khóa có thể khai báo ở cả hai dạng.
func ParseList(value interface{}) []string {
	switch v := value.(type) {
	case string:
		return ParseRoles(v)
	case []string:
		return ParseRoles(strings.Join(v, ","))
	case []interface{}:
		items := make([]string, 0, len(v))
		for _, item := range v {
			items = append(items, fmt.Sprint(item))
		}
		return ParseRoles(strings.Join(items, ","))
	default:
		return nil
	}
}

// LoggingConfig holds logging configuration
type LoggingConfig struct {
	Level  string
	Format string
}

// LoadConfig loads the configuration from environment variables and config files
func LoadConfig() *Config {
	// Load .env file if it exists
	// Try multiple possible locations
	err := godotenv.Load()
	if err != nil {
		// Try loading from the current directory where the binary is run
		err = godotenv.Load(".env")
		if err != nil {
			// Try loading from the project root
			err = godotenv.Load("../../.env")
			if err != nil {
				log.Println("Warning: .env file not found or could not be loaded.")
			} else {
				log.Println(".env file loaded successfully from project root.")
			}
		} else {
			log.Println(".env file loaded successfully from current directory.")
		}
	} else {
		log.Println(".env file loaded successfully.")
	}
	viper.SetConfigName("config")
	viper.SetConfigType("yaml")
	viper.AddConfigPath(".")
	viper.AddConfigPath("./config")
	viper.AddConfigPath("./internal/config")
	viper.AddConfigPath("/etc/api-gateway")

	// Set defaults
	viper.SetDefault("server.port", "8000")
	viper.SetDefault("server.readTimeout", "30s")
	viper.SetDefault("server.writeTimeout", "30s")
	viper.SetDefault("server.shutdownTimeout", "5s")

	viper.SetDefault("jwt.expirationMinutes", 30)
	viper.SetDefault("jwt.refreshExpirationHours", 24)

	viper.SetDefault("auth.coreWriteRoles", "admin,manager")
	viper.SetDefault("cors.allowedOrigins", "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173")

	viper.SetDefault("logging.level", "info")
	viper.SetDefault("logging.format", "json")

	// Bind environment variables
	viper.AutomaticEnv()
	viper.SetEnvPrefix("GATEWAY")

	// Map environment variables to config fields
	viper.BindEnv("server.port", "GATEWAY_PORT")
	viper.BindEnv("services.userAuthServiceURL", "USER_AUTH_SERVICE_URL")
	viper.BindEnv("services.coreOperationServiceURL", "CORE_OPERATION_SERVICE_URL")
	viper.BindEnv("services.aiServiceURL", "AI_SERVICE_URL")
	// Chấp nhận cả JWT_SECRET_KEY và JWT_SECRET (tên biến của auth service)
	viper.BindEnv("jwt.secretKey", "JWT_SECRET_KEY", "JWT_SECRET")
	viper.BindEnv("auth.coreWriteRoles", "CORE_WRITE_ROLES")
	viper.BindEnv("cors.allowedOrigins", "CORS_ALLOWED_ORIGINS")

	// Try to read the config file
	if err := viper.ReadInConfig(); err != nil {
		if _, ok := err.(viper.ConfigFileNotFoundError); !ok {
			log.Fatalf("Error reading config file: %s", err)
		}
		// Config file not found; ignore error if desired
		log.Println("No config file found. Using environment variables and defaults.")
	}

	var config Config

	// Parse durations
	readTimeout, err := time.ParseDuration(viper.GetString("server.readTimeout"))
	if err != nil {
		log.Fatalf("Invalid read timeout: %s", err)
	}

	writeTimeout, err := time.ParseDuration(viper.GetString("server.writeTimeout"))
	if err != nil {
		log.Fatalf("Invalid write timeout: %s", err)
	}

	shutdownTimeout, err := time.ParseDuration(viper.GetString("server.shutdownTimeout"))
	if err != nil {
		log.Fatalf("Invalid shutdown timeout: %s", err)
	}

	config.Server = ServerConfig{
		Port:            viper.GetString("server.port"),
		ReadTimeout:     readTimeout,
		WriteTimeout:    writeTimeout,
		ShutdownTimeout: shutdownTimeout,
	}

	config.Services = ServicesConfig{
		UserAuthServiceURL:      viper.GetString("services.userAuthServiceURL"),
		CoreOperationServiceURL: viper.GetString("services.coreOperationServiceURL"),
		AIServiceURL:            viper.GetString("services.aiServiceURL"),
	}

	config.JWT = JWTConfig{
		SecretKey:              viper.GetString("jwt.secretKey"),
		ExpirationMinutes:      viper.GetInt("jwt.expirationMinutes"),
		RefreshExpirationHours: viper.GetInt("jwt.refreshExpirationHours"),
	}

	config.Auth = AuthConfig{
		CoreWriteRoles: ParseRoles(viper.GetString("auth.coreWriteRoles")),
	}
	config.CORS = CORSConfig{
		AllowedOrigins: ParseList(viper.Get("cors.allowedOrigins")),
	}

	config.Logging = LoggingConfig{
		Level:  viper.GetString("logging.level"),
		Format: viper.GetString("logging.format"),
	}

	// Validate required configuration
	if err := ValidateJWTSecret(config.JWT.SecretKey); err != nil {
		log.Fatal(err)
	}

	if len(config.Auth.CoreWriteRoles) == 0 {
		log.Fatal("CORE_WRITE_ROLES must list at least one role")
	}

	if config.Services.UserAuthServiceURL == "" {
		log.Fatal("Auth service URL is required")
	}

	if config.Services.CoreOperationServiceURL == "" {
		log.Fatal("Sensor service URL is required")
	}

	if config.Services.AIServiceURL == "" {
		log.Fatal("AI service URL is required")
	}

	return &config
}

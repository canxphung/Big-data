import React from 'react';

export const LOGO_SKETCHES = [
  {
    id: 'option-1',
    code: 'Phác thảo 1',
    name: 'Giọt nước & gân lá',
    rationale: 'Gắn trực tiếp chủ đề "Lá và nước": thân giọt nước bao lấy gân lá khoét rỗng (chạy tốt ở 24 px và favicon).',
    renderMark: ({ size = 32, variant = 'color', className = '' }) => {
      const primary = variant === 'mono' ? 'currentColor' : '#0f766e';
      const secondary = variant === 'mono' ? 'currentColor' : '#0369a1';
      return (
        <svg width={size} height={size} viewBox="0 0 32 32" fill="none" className={className} aria-hidden="true">
          <path
            fill={primary}
            fillRule="evenodd"
            clipRule="evenodd"
            d="M16 2.5C22.2 10.2 25.5 15.2 25.5 20.5A9.5 9.5 0 0 1 6.5 20.5C6.5 15.2 9.8 10.2 16 2.5ZM16 9.5C12.7 13.4 10.7 16.9 10.7 20.5A5.3 5.3 0 0 0 21.3 20.5C21.3 16.9 19.3 13.4 16 9.5Z"
          />
          <path
            stroke={secondary}
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M16 26.2V12.8M16 22.8L12.9 19.9M16 22.8L19.1 19.9M16 18.2L13.7 16.1M16 18.2L18.3 16.1"
          />
        </svg>
      );
    },
  },
  {
    id: 'option-2',
    code: 'Phác thảo 2',
    name: 'Mái vòm nhà kính & giọt nước',
    rationale: 'Nhận diện ngay hệ thống tưới nhà kính (gh01–gh03), kết cấu nét rõ ràng ở kích thước nhỏ.',
    renderMark: ({ size = 32, variant = 'color', className = '' }) => {
      const primary = variant === 'mono' ? 'currentColor' : '#0f766e';
      const secondary = variant === 'mono' ? 'currentColor' : '#0369a1';
      return (
        <svg width={size} height={size} viewBox="0 0 32 32" fill="none" className={className} aria-hidden="true">
          <path
            stroke={primary}
            strokeWidth="2.4"
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M5 15.2C7.4 9.5 11.4 6 16 4.5C20.6 6 24.6 9.5 27 15.2M7 13.8V26.5M25 13.8V26.5M4.5 26.5H27.5"
          />
          <path
            fill={secondary}
            d="M16 10.8C19.1 14.8 20.6 17.3 20.6 19.6A4.6 4.6 0 0 1 11.4 19.6C11.4 17.3 12.9 14.8 16 10.8Z"
          />
        </svg>
      );
    },
  },
  {
    id: 'option-3',
    code: 'Phác thảo 3',
    name: 'Giọt nước & 3 vạch dữ liệu',
    rationale: 'Thay biểu tượng sóng wifi cũ bằng 3 thanh dữ liệu cảm biến ngang bên hông giọt nước.',
    renderMark: ({ size = 32, variant = 'color', className = '' }) => {
      const primary = variant === 'mono' ? 'currentColor' : '#0f766e';
      const secondary = variant === 'mono' ? 'currentColor' : '#0369a1';
      return (
        <svg width={size} height={size} viewBox="0 0 32 32" fill="none" className={className} aria-hidden="true">
          <path
            fill={primary}
            d="M15 2.5C18.3 6.6 20.9 10.1 22.3 12.7C22.7 13.4 22.2 14.2 21.4 14.2H19.4C18.7 14.2 18.2 13.8 17.9 13.2C17.1 11.4 16.1 9.6 15 7.8C11.9 12.6 9.8 16.5 9.8 20.5A5.2 5.2 0 0 0 18.2 24.6C18.7 24.2 19.4 24.2 19.9 24.6L21.3 25.9C21.8 26.4 21.8 27.2 21.2 27.6A9.5 9.5 0 0 1 5.5 20.5C5.5 15.1 9 10 15 2.5Z"
          />
          <rect x="15.5" y="14.5" width="8.5" height="2.4" rx="1.2" fill={secondary} />
          <rect x="13.5" y="18.3" width="13.5" height="2.4" rx="1.2" fill={secondary} />
          <rect x="15.5" y="22.1" width="10" height="2.4" rx="1.2" fill={secondary} />
        </svg>
      );
    },
  },
];

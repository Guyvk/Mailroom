---
name: Hyper-Fluid Engineering
colors:
  surface: '#131313'
  surface-dim: '#131313'
  surface-bright: '#3a3939'
  surface-container-lowest: '#0e0e0e'
  surface-container-low: '#1c1b1b'
  surface-container: '#201f1f'
  surface-container-high: '#2a2a2a'
  surface-container-highest: '#353534'
  on-surface: '#e5e2e1'
  on-surface-variant: '#c4c7c8'
  inverse-surface: '#e5e2e1'
  inverse-on-surface: '#313030'
  outline: '#8e9192'
  outline-variant: '#444748'
  surface-tint: '#c6c6c7'
  primary: '#ffffff'
  on-primary: '#2f3131'
  primary-container: '#e2e2e2'
  on-primary-container: '#636565'
  inverse-primary: '#5d5f5f'
  secondary: '#70ffba'
  on-secondary: '#003822'
  secondary-container: '#01e599'
  on-secondary-container: '#00613e'
  tertiary: '#ffffff'
  on-tertiary: '#1000a9'
  tertiary-container: '#e1e0ff'
  on-tertiary-container: '#4f51dd'
  error: '#ffb4ab'
  on-error: '#690005'
  error-container: '#93000a'
  on-error-container: '#ffdad6'
  primary-fixed: '#e2e2e2'
  primary-fixed-dim: '#c6c6c7'
  on-primary-fixed: '#1a1c1c'
  on-primary-fixed-variant: '#454747'
  secondary-fixed: '#4dffb2'
  secondary-fixed-dim: '#00e297'
  on-secondary-fixed: '#002112'
  on-secondary-fixed-variant: '#005234'
  tertiary-fixed: '#e1e0ff'
  tertiary-fixed-dim: '#c0c1ff'
  on-tertiary-fixed: '#07006c'
  on-tertiary-fixed-variant: '#2f2ebe'
  background: '#131313'
  on-background: '#e5e2e1'
  surface-variant: '#353534'
  surface-elevated: '#171717'
  border-subtle: '#262626'
  text-muted: '#a3a3a3'
  glow-primary: rgba(255, 255, 255, 0.1)
  accent-gradient: 'linear-gradient(135deg, #00e599 0%, #6366f1 100%)'
typography:
  headline-xl:
    fontFamily: Hanken Grotesk
    fontSize: 48px
    fontWeight: '700'
    lineHeight: '1.1'
    letterSpacing: -0.04em
  headline-lg:
    fontFamily: Hanken Grotesk
    fontSize: 32px
    fontWeight: '600'
    lineHeight: '1.2'
    letterSpacing: -0.02em
  headline-lg-mobile:
    fontFamily: Hanken Grotesk
    fontSize: 24px
    fontWeight: '600'
    lineHeight: '1.2'
  body-md:
    fontFamily: Inter
    fontSize: 16px
    fontWeight: '400'
    lineHeight: '1.6'
    letterSpacing: -0.01em
  body-sm:
    fontFamily: Inter
    fontSize: 14px
    fontWeight: '400'
    lineHeight: '1.5'
  code-sm:
    fontFamily: JetBrains Mono
    fontSize: 13px
    fontWeight: '400'
    lineHeight: '1.6'
  label-caps:
    fontFamily: JetBrains Mono
    fontSize: 11px
    fontWeight: '600'
    lineHeight: '1.0'
    letterSpacing: 0.1em
rounded:
  sm: 0.25rem
  DEFAULT: 0.5rem
  md: 0.75rem
  lg: 1rem
  xl: 1.5rem
  full: 9999px
spacing:
  unit: 4px
  gutter: 24px
  margin-mobile: 16px
  margin-desktop: 64px
  max-width: 1440px
---

## Brand & Style

The design system embodies a "Hyper-Fluid" aesthetic, specifically tailored for AI-native platforms where the boundary between human intent and machine execution is seamless. The brand personality is precise, high-fidelity, and intellectually sophisticated, targeting a technical audience of builders and creators.

The visual style is a fusion of **Modern Minimalist** and **Glassmorphism**, emphasizing depth through light rather than physical texture. It leverages deep blacks, vibrant accents, and micro-interactions to create a workspace that feels like a premium engineering tool. The interface should evoke a sense of limitless potential—clean enough to stay out of the way, yet polished enough to feel like a high-end operating system.

## Colors

This design system is natively **dark-first**. The palette is anchored by a deep neutral black (`#0a0a0a`) to ensure maximum contrast for high-fidelity typography and glowing accent elements. 

- **Primary:** Pure white is used for high-impact typography and primary actions, representing clarity.
- **Secondary:** A vibrant Mint-Green (`#00e599`) signifies "active" AI states, success, and creation.
- **Tertiary:** An Indigo (`#6366f1`) is used for technical accents and interactive hover states.
- **Surface Strategy:** Layers are built using incremental steps of grey. The background is near-black, while cards and floating panels use `#171717`. Borders are kept extremely subtle (`#262626`) to maintain a "borderless" feel until interaction.

## Typography

The typography strategy balances high-impact marketing with functional engineering. 

- **Display & Headlines:** Use **Hanken Grotesk** for a sharp, contemporary feel. Tighten the letter spacing on larger headings to create a dense, "engineered" look.
- **Body & UI:** Use **Inter** for its exceptional readability in dense interfaces. It should be used for all inputs, descriptions, and primary navigation.
- **Technical/Mono:** Use **JetBrains Mono** for code snippets, metadata, and status labels. This reinforces the "AI-native/built-by-engineers" aesthetic. 
- **Hierarchy:** Use font weight and color (white vs. muted grey) rather than massive size differences to distinguish hierarchy in complex dashboards.

## Layout & Spacing

The layout philosophy follows a **Fluid Grid** model with generous internal padding to avoid visual clutter in technical views.

- **Grid:** Use a 12-column grid for desktop. For the main application workspace, utilize a "Sidebar + Flexible Stage" model where the stage can expand and contract based on the complexity of the AI output.
- **Spacing Rhythm:** Based on a 4px baseline. Most UI elements should use 8px (sm), 16px (md), or 24px (lg) for padding.
- **Responsive Behavior:** On mobile, margins reduce to 16px and the layout collapses to a single-column stack. Hide non-essential secondary sidebars behind a drawer mechanism.

## Elevation & Depth

Depth in this design system is conveyed through **Tonal Layering** and **Backdrop Blurs** rather than traditional drop shadows.

- **Surface Levels:** The background is the lowest level. Surface containers (cards, sidebars) sit on top with a slight lighten (`#171717`).
- **Glassmorphism:** Modals, dropdowns, and floating toolbars should use a `backdrop-filter: blur(12px)` with a semi-transparent background (`rgba(23, 23, 23, 0.8)`).
- **Interactive Glow:** Instead of shadows, use subtle outer glows (1-2px spread) in the primary or secondary color to indicate focused or "AI-processing" states.
- **Outlines:** Use 1px solid borders (`#262626`) for all containers to maintain structural definition without adding visual weight.

## Shapes

The shape language is "Soft-Tech"—calculated and clean.

- **Containers:** Use a standard 8px (0.5rem) radius for cards and larger containers to balance the sharpness of the dark theme.
- **Interaction Elements:** Buttons and input fields should follow the same 8px radius.
- **Special Elements:** Tags or "AI-status" indicators can use a full-pill radius (rounded-full) to distinguish them from structural layout components.
- **Consistency:** Avoid mixing radius values significantly; use the `rounded-lg` (1rem) only for large overlays or modals.

## Components

- **Buttons:** Primary buttons are solid white with black text for maximum "pop." Secondary buttons use a subtle border-only style with a slight hover-fill.
- **Input Fields:** Dark backgrounds (`#0a0a0a`) with a 1px border. On focus, the border transitions to white or the accent gradient.
- **Chips/Badges:** Use JetBrains Mono for the text. Use low-opacity fills (e.g., 10% opacity of the secondary color) to keep them from distracting from the main content.
- **Cards:** No shadows. Use a subtle border and a slightly lighter background than the main canvas. Include a "glow" hover state.
- **AI-Prompt Bar:** A specialized input component. Centered, larger padding, with a distinctive gradient border or a subtle backdrop blur to signify its importance as the primary "engine" of the product.
- **Progress Indicators:** Use the secondary Mint-Green for all "active" or "loading" states, often represented by a thin, glowing indeterminate bar at the top of a container.
import React from 'react';
import { useSegmentList } from '@/hooks/useSegmentList';
import { TargetingRuleBuilderCore, TargetingRuleBuilderProps } from './TargetingRuleBuilderCore';

/**
 * The dashboard's rule builder: the core (TargetingRuleBuilderCore.tsx) with
 * the dashboard's segment list, loaded through the API client once a
 * condition uses a segment operator.
 */
export function TargetingRuleBuilder(props: TargetingRuleBuilderProps) {
  return <TargetingRuleBuilderCore {...props} useSegments={useSegmentList} />;
}
